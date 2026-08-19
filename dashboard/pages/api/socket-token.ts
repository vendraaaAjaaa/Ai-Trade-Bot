import crypto from 'crypto';
import type { NextApiRequest, NextApiResponse } from 'next';

export default function socketTokenHandler(req: NextApiRequest, res: NextApiResponse): void {
  if (req.method !== 'GET') {
    res.setHeader('Allow', 'GET');
    res.status(405).json({ error: { code: 'METHOD_NOT_ALLOWED', message: 'GET required' } });
    return;
  }

  const secret = process.env['BACKEND_API_TOKEN'] || process.env['DASHBOARD_API_TOKEN'] || '';
  if (!secret) {
    res.status(503).json({ error: { code: 'BACKEND_TOKEN_NOT_CONFIGURED', message: 'Socket authentication is not configured' } });
    return;
  }

  const expiresAt = Date.now() + 60_000;
  const nonce = crypto.randomBytes(18).toString('base64url');
  const payload = `${expiresAt}.${nonce}`;
  const signature = crypto.createHmac('sha256', secret).update(payload).digest('hex');

  res.setHeader('Cache-Control', 'no-store, max-age=0');
  res.status(200).json({ token: `${payload}.${signature}`, expiresAt });
}
