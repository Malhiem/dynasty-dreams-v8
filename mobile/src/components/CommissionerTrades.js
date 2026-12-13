import React, { useCallback, useEffect, useState } from 'react';
import { View, Text, TouchableOpacity, Alert, StyleSheet } from 'react-native';
import api from '../lib/api';
import { useSocket } from '../hooks/useSocket';
import { loadFailure, showActionError } from '../lib/errors';
import { teamTrades, decisionsFor, tradeStatusLine, tradeSummary, DECISION_TEXT } from '../lib/commissioner';

// Commissioner mode: the viewed team's open trades. Opening one is logged in the league activity feed; a trade in its
// review window can be cancelled and one held at the veto threshold can be let through. A commissioner cannot accept for a team.
export default function CommissionerTrades({ leagueId, teamId, teamName }) {
  const [trades, setTrades] = useState(null);
  const [error, setError] = useState(null);
  const [opened, setOpened] = useState({});   // trade id -> true once the server has logged the view
  const [busy, setBusy] = useState(null);

  const load = useCallback(async () => {
    try {
      const { data } = await api.get(`/leagues/${leagueId}/pending-trades`);
      setTrades(teamTrades(data?.pending_trades || [], teamId));
      setError(null);
    } catch (e) { setError(loadFailure(e, 'pending trades')); }
  }, [leagueId, teamId]);

  useEffect(() => { setTrades(null); setOpened({}); load(); }, [load]);
  useSocket(leagueId ? `league_${leagueId}` : null, { trade_processed: load });

  const view = (trade) => Alert.alert(
    'Commissioner action — view trade',
    `You are about to view a pending trade for ${teamName}. This is logged in the league activity feed. Proceed?`,
    [{ text: 'No', style: 'cancel' }, { text: 'Yes', onPress: async () => {
      try { await api.post(`/trades/${trade._id}/commissioner-view`); setOpened((o) => ({ ...o, [trade._id]: true })); }
      catch (e) { showActionError(e, 'Could not open the trade'); }
    } }],
  );

  const decide = (trade, decision) => {
    const text = DECISION_TEXT[decision];
    Alert.alert(text.title, text.body, [{ text: 'No', style: 'cancel' }, { text: text.button, style: decision === 'cancel' ? 'destructive' : 'default', onPress: async () => {
      setBusy(trade._id);
      try { await api.post(`/trades/${trade._id}/veto-decision`, { decision }); Alert.alert(text.done); await load(); }
      catch (e) { showActionError(e, 'Could not update the trade'); }
      setBusy(null);
    } }]);
  };

  if (error) return <Text style={s.error} testID="commissioner-trades-error">{error}</Text>;
  if (!trades || trades.length === 0) return null;
  return (
    <View style={s.card} testID="commissioner-trades">
      <Text style={s.title}>🛡️ COMMISSIONER · PENDING TRADES ({trades.length})</Text>
      {trades.map((t) => (
        <View key={t._id} style={s.trade} testID={`commissioner-trade-${t._id}`}>
          <Text style={s.teams}>{opened[t._id] ? `${t.proposer_team_name} ↔ ${t.target_team_name}` : 'Pending trade'}</Text>
          <Text style={s.meta}>{opened[t._id] ? tradeSummary(t) : 'Details hidden — open to view'}</Text>
          <Text style={s.meta}>{tradeStatusLine(t)}</Text>
          <View style={s.actions}>
            {!opened[t._id] ? (
              <TouchableOpacity testID={`commissioner-view-${t._id}`} style={s.btn} onPress={() => view(t)}><Text style={s.btnText}>View</Text></TouchableOpacity>
            ) : decisionsFor(t).map((d) => (
              <TouchableOpacity key={d} testID={`commissioner-${d}-${t._id}`} disabled={busy === t._id} style={[s.btn, d === 'cancel' && s.danger, busy === t._id && s.dim]} onPress={() => decide(t, d)}>
                <Text style={[s.btnText, d === 'cancel' && s.dangerText]}>{DECISION_TEXT[d].button}</Text>
              </TouchableOpacity>
            ))}
          </View>
        </View>
      ))}
    </View>
  );
}

const s = StyleSheet.create({
  card: { marginHorizontal: 10, marginTop: 8, padding: 12, borderRadius: 10, borderWidth: 1, borderColor: 'rgba(251,191,36,0.4)', backgroundColor: 'rgba(251,191,36,0.06)' },
  title: { color: '#FBBF24', fontSize: 11, fontWeight: '800', letterSpacing: 0.5, marginBottom: 8 },
  trade: { paddingVertical: 8, borderTopWidth: 1, borderTopColor: 'rgba(255,255,255,0.06)' },
  teams: { color: '#fff', fontSize: 13, fontWeight: '700' },
  meta: { color: '#A1A1AA', fontSize: 11, marginTop: 2 },
  actions: { flexDirection: 'row', gap: 8, marginTop: 8 },
  btn: { paddingVertical: 7, paddingHorizontal: 14, borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.2)' },
  btnText: { color: '#fff', fontSize: 12, fontWeight: '700' },
  danger: { borderColor: 'rgba(239,68,68,0.6)' },
  dangerText: { color: '#F87171' },
  dim: { opacity: 0.5 },
  error: { color: '#F87171', fontSize: 12, marginHorizontal: 14, marginTop: 8 },
});
