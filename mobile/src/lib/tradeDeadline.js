// Trade response deadlines. Same keys and wording as the web app
// (frontend/src/lovable/lib/tradeDeadline.js) and the server
// (backend/services/trade_deadline.py).
export const DEADLINE_OPTIONS = [
  { value: '30m', label: '30 minutes' },
  { value: '1h', label: '1 hour' },
  { value: '2h', label: '2 hours' },
  { value: '4h', label: '4 hours' },
  { value: '6h', label: '6 hours' },
  { value: '12h', label: '12 hours' },
  { value: '1d', label: '1 day' },
  { value: '2d', label: '2 days' },
  { value: '3d', label: '3 days' },
  { value: '5d', label: '5 days' },
  { value: '1w', label: '1 week' },
  { value: 'indefinite', label: 'Indefinite' },
];

export function deadlineLabel(key) {
  return (DEADLINE_OPTIONS.find((o) => o.value === key) || DEADLINE_OPTIONS[DEADLINE_OPTIONS.length - 1]).label;
}

// "Expires in 3h 20m" / "No deadline" / "Expired" for a response_expires_at.
export function deadlineText(expiresAt, now = Date.now()) {
  if (!expiresAt) return 'No deadline';
  const ms = new Date(expiresAt).getTime() - now;
  if (Number.isNaN(ms)) return 'No deadline';
  if (ms <= 0) return 'Expired';
  const mins = Math.round(ms / 60000);
  if (mins < 60) return `Expires in ${Math.max(mins, 1)}m`;
  const hrs = Math.floor(mins / 60);
  if (hrs < 24) return `Expires in ${hrs}h ${mins % 60}m`;
  const days = Math.floor(hrs / 24);
  return `Expires in ${days}d ${hrs % 24}h`;
}

// Red when under an hour is left, so a closing deadline stands out.
export function deadlineColor(expiresAt, now = Date.now()) {
  if (!expiresAt) return '#A1A1AA';
  const ms = new Date(expiresAt).getTime() - now;
  return ms <= 3600000 ? '#FF4D4F' : '#FFB020';
}

// One short asset line for a trade side, from either trade shape
// (regular trades use asset_type/player_name, pick trades use type/year/round).
export function assetText(a) {
  const kind = a.asset_type || a.type;
  if (kind === 'pick') return `${a.year || ''} round ${a.round || '?'} pick`.trim();
  return a.player_name || a.name || 'Player';
}
export const sideText = (assets) => (assets && assets.length ? assets.map(assetText).join(', ') : 'nothing');
