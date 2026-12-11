// En local usa el backend Flask directo; en Vercel usa el rewrite público /api.
export const API_BASE = import.meta.env.DEV
  ? `http://${typeof window !== 'undefined' ? window.location.hostname : '127.0.0.1'}:5000/api`
  : '/api'
