const { DEADLINE_OPTIONS, deadlineText, deadlineColor, deadlineLabel, sideText } = require('../src/lib/tradeDeadline');
const fs = require('fs');
const path = require('path');

const NOW = Date.parse('2026-01-01T00:00:00Z');
const at = (ms) => new Date(NOW + ms).toISOString();

describe('trade response deadlines on mobile', () => {
  test('options match the web app and the server, in order', () => {
    expect(DEADLINE_OPTIONS.map((o) => o.value)).toEqual(
      ['30m', '1h', '2h', '4h', '6h', '12h', '1d', '2d', '3d', '5d', '1w', 'indefinite']);
    expect(DEADLINE_OPTIONS.map((o) => o.label)).toEqual(
      ['30 minutes', '1 hour', '2 hours', '4 hours', '6 hours', '12 hours', '1 day', '2 days', '3 days', '5 days', '1 week', 'Indefinite']);
    const web = fs.readFileSync(path.join(__dirname, '../../frontend/src/lovable/lib/tradeDeadline.js'), 'utf8');
    for (const o of DEADLINE_OPTIONS) expect(web).toContain(`value: "${o.value}", label: "${o.label}"`);
  });

  test('countdown wording matches the web', () => {
    expect(deadlineText(null, NOW)).toBe('No deadline');
    expect(deadlineText(at(-1000), NOW)).toBe('Expired');
    expect(deadlineText(at(20 * 1000), NOW)).toBe('Expires in 1m');
    expect(deadlineText(at(45 * 60000), NOW)).toBe('Expires in 45m');
    expect(deadlineText(at(200 * 60000), NOW)).toBe('Expires in 3h 20m');
    expect(deadlineText(at((26 * 60) * 60000), NOW)).toBe('Expires in 1d 2h');
  });

  test('a deadline under an hour away is flagged', () => {
    expect(deadlineColor(at(30 * 60000), NOW)).toBe('#FF4D4F');
    expect(deadlineColor(at(5 * 3600000), NOW)).toBe('#FFB020');
    expect(deadlineColor(null, NOW)).toBe('#A1A1AA');
  });

  test('labels fall back to Indefinite, and both trade shapes read', () => {
    expect(deadlineLabel('4h')).toBe('4 hours');
    expect(deadlineLabel(undefined)).toBe('Indefinite');
    expect(sideText([{ type: 'pick', year: 2027, round: 1 }, { asset_type: 'player', player_name: 'A. Matthews' }]))
      .toBe('2027 round 1 pick, A. Matthews');
    expect(sideText([])).toBe('nothing');
  });
});
