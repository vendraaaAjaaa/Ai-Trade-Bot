import type { TradingSignal, AIValidationResult, AgentResult } from '../../utils/types';
import type { StrategyMode } from '../../utils/types2';
import { VolumeAgent, PatternAgent, IndicatorAgent, MEVAgent, RiskAgent } from '../agents/agentDefinitions';
import { CodexTradingAgent } from '../codex/codexAgent';
import { GeminiTradingAgent } from '../gemini/geminiAgent';
import { createLogger } from '../../utils/logger';
import { redis, CacheKeys } from '../../redis/client';
import { config } from '../../config';
import { strategyManager } from '../../strategy/strategyModes';

const log = createLogger('reasoning');

// =============================================
// MULTI-AGENT REASONING ENGINE
// =============================================
// Deterministic agents are the stable baseline. Codex/Gemini are validators,
// never direct order generators. CLI fallback output is intentionally NOT given
// a second AI weight because it is derived from the same local signal features.
//
// Dynamic weighting:
//   both real CLIs: deterministic 55%, Codex 25%, Gemini 20%
//   Codex only:     deterministic 65%, Codex 35%
//   Gemini only:    deterministic 70%, Gemini 30%
//   no real CLI:    deterministic 100%
//
// In live mode, AI_REQUIRE_REAL_CLI_LIVE=true makes loss of both real CLIs a
// fail-closed condition. Dry-run/replay can continue deterministically.
// =============================================

export class ReasoningEngine {
  private readonly deterministicAgents = [
    new VolumeAgent(),
    new PatternAgent(),
    new IndicatorAgent(),
    new MEVAgent(),
    new RiskAgent(),
  ];

  private readonly cliAgents = [
    new CodexTradingAgent(),
    new GeminiTradingAgent(),
  ];

  async validateSignal(signal: TradingSignal): Promise<AIValidationResult> {
    const mode = strategyManager.getMode();
    const threshold = this.thresholdFor(mode);

    log.info(
      { pair: signal.pair, direction: signal.direction, confidence: signal.confidence, mode, threshold },
      'Reasoning engine: deterministic baseline + available real CLI validators',
    );

    // Cache exactly this signal, not merely pair+direction. Reusing an AI verdict
    // across different entries/stops/indicator snapshots can approve the wrong setup.
    const cacheKey = CacheKeys.agentCache('v3', signal.id);
    const cached = await redis.getJson<AIValidationResult>(cacheKey);
    if (cached && Date.now() - cached.timestamp < 3 * 60 * 1000) {
      log.debug({ signalId: signal.id }, 'Returning per-signal cached validation');
      return cached;
    }

    const allAgents = [...this.deterministicAgents, ...this.cliAgents];
    const settled = await Promise.allSettled(allAgents.map((a) => a.analyzeSignal(signal)));

    const agentResults: AgentResult[] = settled.map((r, i) => {
      if (r.status === 'fulfilled') return r.value;
      log.warn({ agent: allAgents[i]!.name, reason: r.reason }, 'Agent failed');
      return {
        agentName: allAgents[i]!.name,
        analysis: 'Agent unavailable.',
        score: 50,
        flags: ['INFO: Agent did not respond'],
        available: false,
        isFallback: true,
      };
    });

    const deterministic = agentResults.slice(0, 5);
    const codex = agentResults.find((r) => r.agentName === 'CodexCLIAgent');
    const gemini = agentResults.find((r) => r.agentName === 'GeminiCLIAgent');
    const codexReal = codex?.available === true && codex.isFallback !== true;
    const geminiReal = gemini?.available === true && gemini.isFallback !== true;

    const deterministicScore = avg(deterministic.map((r) => r.score));
    const weights = this.weights(codexReal, geminiReal);
    const weighted =
      deterministicScore * weights.deterministic +
      (codexReal ? codex!.score * weights.codex : 0) +
      (geminiReal ? gemini!.score * weights.gemini : 0);

    const realCliAgents = [
      ...(codexReal ? ['CodexCLIAgent'] : []),
      ...(geminiReal ? ['GeminiCLIAgent'] : []),
    ];
    const fallbackAgents = [
      ...(!codexReal ? ['CodexCLIAgent'] : []),
      ...(!geminiReal ? ['GeminiCLIAgent'] : []),
    ];

    const missingRequiredCli =
      config.trading.mode === 'live' &&
      config.aiValidation.requireRealCliInLive &&
      realCliAgents.length === 0;

    const vetoed = this.hardVeto(agentResults);
    const isValid = !config.aiValidation.enabled
      ? true
      : !missingRequiredCli && weighted >= threshold && !vetoed;

    const risks = agentResults.flatMap((r) =>
      r.flags.filter((f) => /^(WARN|RISK|ERROR)/i.test(f)),
    );
    if (missingRequiredCli) {
      risks.push('ERROR: live mode requires at least one real CLI validator, but Codex/Gemini were unavailable');
    }

    const reasoning = agentResults
      .map((r) => `[${r.agentName}] score=${r.score} source=${r.available === true ? 'real-cli' : r.isFallback ? 'fallback' : 'deterministic'}\n${r.analysis}`)
      .join('\n\n');

    const journal = this.journal(signal, agentResults, weighted);

    const result: AIValidationResult = {
      isValid,
      confidence: Math.round(weighted),
      threshold,
      deterministicScore: Math.round(deterministicScore),
      ...(codexReal ? { codexScore: codex!.score } : {}),
      ...(geminiReal ? { geminiScore: gemini!.score } : {}),
      realCliAgents,
      fallbackAgents,
      weights,
      reasoning,
      risks,
      journal,
      agentResults,
      timestamp: Date.now(),
    };

    await redis.setJson(cacheKey, result, 180);

    log.info({
      pair: signal.pair,
      signalId: signal.id,
      isValid,
      weighted: weighted.toFixed(1),
      threshold,
      deterministicScore: deterministicScore.toFixed(1),
      codexScore: codexReal ? codex!.score : 'fallback',
      geminiScore: geminiReal ? gemini!.score : 'fallback',
      realCliAgents,
      vetoed,
      risks: risks.length,
    }, 'Validation complete');

    return result;
  }

  private thresholdFor(mode: StrategyMode): number {
    return config.aiValidation.thresholds[mode];
  }

  private weights(codexReal: boolean, geminiReal: boolean): AIValidationResult['weights'] {
    if (codexReal && geminiReal) return { deterministic: 0.55, codex: 0.25, gemini: 0.20 };
    if (codexReal) return { deterministic: 0.65, codex: 0.35, gemini: 0 };
    if (geminiReal) return { deterministic: 0.70, codex: 0, gemini: 0.30 };
    return { deterministic: 1, codex: 0, gemini: 0 };
  }

  private hardVeto(results: AgentResult[]): boolean {
    const riskAgent = results.find((r) => r.agentName === 'RiskAgent');
    if (riskAgent && riskAgent.score < 25) return true;

    // A deterministic CLI fallback must never behave like an independent AI veto.
    for (const result of results.filter((r) => r.available === true && (r.agentName === 'CodexCLIAgent' || r.agentName === 'GeminiCLIAgent'))) {
      const criticalRisks = result.flags.filter((f) => /^(WARN|RISK|ERROR)/i.test(f)).length;
      if (
        result.score <= config.aiValidation.realCliVetoScore &&
        criticalRisks >= config.aiValidation.realCliRiskVetoCount
      ) return true;
    }

    return false;
  }

  private journal(signal: TradingSignal, results: AgentResult[], score: number): string {
    const cliJournal = results
      .filter((r) => r.available === true && (r.agentName === 'CodexCLIAgent' || r.agentName === 'GeminiCLIAgent'))
      .map((r) => r.analysis)
      .filter((a) => a.length > 20 && !a.includes('unavailable') && !a.includes('Fallback'))
      .join(' ');

    const v = signal.volumeAnalysis;
    const p = signal.patternAnalysis;
    const i = signal.indicators;
    const parts: string[] = [];

    parts.push(`${signal.pair} ${signal.direction} at ${signal.entry.toFixed(2)}.`);
    if (cliJournal) parts.push(cliJournal);
    if (v.isWhaleActivity)  parts.push(`Whale volume (${v.volumeRatio.toFixed(1)}x).`);
    if (v.isLiquiditySweep) parts.push('Liquidity sweep complete.');
    if (v.isAbsorption)     parts.push('Absorption confirmed.');
    if (p.isBOS)            parts.push('BOS confirmed.');
    if (p.isCHOCH)          parts.push('CHOCH detected.');
    if (p.hasOrderBlock)    parts.push(`OB @ ${p.orderBlockLevel?.toFixed(2)}.`);
    if (p.hasFairValueGap)  parts.push('FVG filling.');
    parts.push(`${i.trend.toUpperCase()} EMA, RSI ${i.rsi.toFixed(1)}, MACD ${i.macdHistogram > 0 ? '▲' : '▼'}.`);
    parts.push(`RR ${signal.riskReward.toFixed(2)}:1 | AI validation ${score.toFixed(0)}/100.`);

    return parts.join(' ');
  }
}

function avg(arr: number[]): number {
  return arr.length > 0 ? arr.reduce((a, b) => a + b, 0) / arr.length : 50;
}

export const reasoningEngine = new ReasoningEngine();
