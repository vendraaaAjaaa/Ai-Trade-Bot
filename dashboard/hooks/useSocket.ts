import { useEffect, useRef, useState, useCallback } from 'react';
import { io, Socket } from 'socket.io-client';

const API_URL = process.env.NEXT_PUBLIC_API_URL || 'http://localhost:3001';

interface SocketState {
  isConnected: boolean;
  lastSignal: any | null;
  lastPosition: any | null;
  replayCandle: any | null;
  replayTrade: any | null;
}

interface SocketTokenResponse {
  token: string;
  expiresAt: number;
}

export function useSocket() {
  const socketRef = useRef<Socket | null>(null);
  const [state, setState] = useState<SocketState>({
    isConnected: false,
    lastSignal: null,
    lastPosition: null,
    replayCandle: null,
    replayTrade: null,
  });

  useEffect(() => {
    let disposed = false;

    async function fetchSocketToken(): Promise<string> {
      const tokenResponse = await fetch('/api/socket-token', {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (!tokenResponse.ok) throw new Error('Socket token request failed');
      const { token } = await tokenResponse.json() as SocketTokenResponse;
      return token;
    }

    async function connect(): Promise<void> {
      try {
        // The browser receives only a one-minute HMAC token. The long-lived backend
        // bearer secret remains server-side in the Next.js API route.
        const token = await fetchSocketToken();
        if (disposed) return;

        const socket = io(API_URL, {
          auth: { token },
          transports: ['websocket', 'polling'],
          reconnectionDelay: 1000,
          reconnectionAttempts: 10,
        });

        socketRef.current = socket;

        socket.on('connect', () => {
          setState((s) => ({ ...s, isConnected: true }));
        });

        socket.on('disconnect', () => {
          setState((s) => ({ ...s, isConnected: false }));
        });

        let refreshingAuth = false;
        socket.on('connect_error', () => {
          setState((s) => ({ ...s, isConnected: false }));
          if (disposed || refreshingAuth) return;
          refreshingAuth = true;
          void fetchSocketToken()
            .then((freshToken) => {
              if (disposed) return;
              socket.auth = { token: freshToken };
              if (!socket.connected) socket.connect();
            })
            .finally(() => { refreshingAuth = false; });
        });

        socket.on('signal', (signal: any) => {
          setState((s) => ({ ...s, lastSignal: signal }));
        });

        socket.on('position_opened', (data: any) => {
          setState((s) => ({ ...s, lastPosition: data?.position ?? data }));
        });

        socket.on('position_closed', (data: any) => {
          setState((s) => ({ ...s, lastPosition: data.position }));
        });

        socket.on('replay_candle', (data: any) => {
          setState((s) => ({ ...s, replayCandle: data }));
        });

        socket.on('replay_trade', (trade: any) => {
          setState((s) => ({ ...s, replayTrade: trade }));
        });
      } catch {
        if (!disposed) setState((s) => ({ ...s, isConnected: false }));
      }
    }

    void connect();

    return () => {
      disposed = true;
      socketRef.current?.disconnect();
      socketRef.current = null;
    };
  }, []);

  const subscribe = useCallback((pair: string) => {
    socketRef.current?.emit('subscribe', pair);
  }, []);

  return { ...state, subscribe, socket: socketRef.current };
}
