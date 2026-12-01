import React, { useEffect, useMemo, useState } from 'react';
import { View, Text, ScrollView, TouchableOpacity, TextInput, StyleSheet, SafeAreaView, Alert, ActivityIndicator } from 'react-native';
import api from '../lib/api';
import LoadError from '../components/LoadError';
import DeadlinePicker from '../components/DeadlinePicker';
import { loadFailure, showActionError } from '../lib/errors';
import {
  playerRows, pickRows, pickLabel, toggleId, buildProposal, buildCounter,
  buildPickTradeEdit, selectionFromWire, canSend,
} from '../lib/tradeMaker';

// The mobile trade maker, same flow as the web one:
//   their roster -> your roster and picks -> review (message, respond-within).
// Modes (route.params.mode):
//   new      send a trade to `targetTeam`
//   counter  answer `trade` with a different offer
//   editPick change an in-draft pick trade that is waiting on you
export default function TradeMakerScreen({ route, navigation }) {
  const { mode = 'new', leagueId, myTeam, targetTeam, trade } = route.params || {};
  const isEdit = mode === 'editPick';
  const [step, setStep] = useState('their');
  const [theirPlayers, setTheirPlayers] = useState([]);
  const [theirPicks, setTheirPicks] = useState([]);
  const [myPlayers, setMyPlayers] = useState([]);
  const [myPicks, setMyPicks] = useState([]);
  const [theirSel, setTheirSel] = useState([]);   // player ids (picks too when editing)
  const [mySel, setMySel] = useState([]);         // player ids
  const [myPickSel, setMyPickSel] = useState([]);
  const [theirPickSel, setTheirPickSel] = useState([]);
  const [message, setMessage] = useState('');
  const [responseDeadline, setResponseDeadline] = useState(trade?.deadline || 'indefinite');
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);

  const load = async () => {
    setLoading(true); setLoadError(null);
    try {
      const get = (url) => api.get(url).then((r) => r.data);
      const [tp, mp, mk] = await Promise.all([
        get(`/roster/${targetTeam.id}/detail`), get(`/roster/${myTeam.id}/detail`),
        get(`/teams/${myTeam.id}/draft-picks`).catch(() => []),
      ]);
      setTheirPlayers(playerRows(tp?.players)); setMyPlayers(playerRows(mp?.players)); setMyPicks(pickRows(mk));
      if (isEdit) setTheirPicks(pickRows(await get(`/teams/${targetTeam.id}/draft-picks`).catch(() => [])));
    } catch (e) {
      setLoadError(loadFailure(e, 'the rosters'));
    }
    setLoading(false);
  };
  useEffect(() => { load(); }, []);

  // Editing opens with the trade's current assets already chosen.
  useEffect(() => {
    if (!isEdit || !trade) return;
    const all = [
      ...selectionFromWire(trade.proposer_assets, trade.proposer_team_id),
      ...selectionFromWire(trade.receiver_assets, trade.receiver_team_id),
    ];
    const mine = (a) => a.ownerTeamId === myTeam.id;
    setMySel(all.filter((a) => mine(a) && a.kind === 'player').map((a) => a.id));
    setMyPickSel(all.filter((a) => mine(a) && a.kind === 'pick').map((a) => a.id));
    setTheirSel(all.filter((a) => !mine(a) && a.kind === 'player').map((a) => a.id));
    setTheirPickSel(all.filter((a) => !mine(a) && a.kind === 'pick').map((a) => a.id));
  }, [isEdit, trade, myTeam?.id]);

  const byId = (list) => Object.fromEntries(list.map((x) => [x.id, x]));
  const totals = { offered: mySel.length + myPickSel.length, requested: theirSel.length + theirPickSel.length };

  const send = async () => {
    if (sending) return;
    if (!canSend(totals)) { Alert.alert('Add at least one player or pick'); return; }
    setSending(true);
    try {
      if (isEdit) {
        const players = { ...byId(myPlayers), ...byId(theirPlayers) };
        const picks = { ...byId(myPicks), ...byId(theirPicks) };
        const own = (ids, ownerTeamId, kind) => ids.map((id) => ({
          kind, id, ownerTeamId, ...(kind === 'pick' ? picks[id] : players[id]) || {},
        }));
        const selected = [
          ...own(mySel, myTeam.id, 'player'), ...own(myPickSel, myTeam.id, 'pick'),
          ...own(theirSel, targetTeam.id, 'player'), ...own(theirPickSel, targetTeam.id, 'pick'),
        ];
        await api.post(`/drafts/${leagueId}/pick-trade/${trade.id}/edit`, buildPickTradeEdit({
          selected, proposerTeamId: trade.proposer_team_id, receiverTeamId: trade.receiver_team_id, responseDeadline,
        }));
        Alert.alert('Trade updated', `Sent back to ${targetTeam.name} to accept.`);
      } else {
        const sel = { theirPlayerIds: theirSel, myPlayerIds: mySel, myPickIds: myPickSel, message, responseDeadline };
        if (mode === 'counter') {
          await api.post(`/trades/${trade.id}/respond`, buildCounter(sel));
          Alert.alert('Counter offer sent', `${targetTeam.name} will see it in their trades.`);
        } else {
          await api.post('/trades', buildProposal({ leagueId, targetTeamId: targetTeam.id, ...sel }));
          Alert.alert('Trade proposal sent', `${targetTeam.name} will decide whether to accept, counter, or reject.`);
        }
      }
      navigation.goBack();
    } catch (e) {
      showActionError(e, 'Could not send the trade');
    }
    setSending(false);
  };

  const title = { new: 'Propose a trade', counter: 'Counter offer', editPick: 'Edit pick trade' }[mode];
  const steps = { their: `${targetTeam?.name}'s roster`, mine: 'Your roster', review: 'Review' };
  const next = { their: 'mine', mine: 'review' }[step];

  const Row = ({ selected, onPress, main, sub, id }) => (
    <TouchableOpacity testID={id} style={[s.row, selected && s.rowOn]} onPress={onPress}>
      <Text style={s.check}>{selected ? '✓' : '○'}</Text>
      <View style={{ flex: 1 }}>
        <Text style={s.rowMain}>{main}</Text>
        {sub ? <Text style={s.rowSub}>{sub}</Text> : null}
      </View>
    </TouchableOpacity>
  );
  const playerRow = (p, sel, setSel) => (
    <Row key={p.id} id={`pick-player-${p.id}`} selected={sel.includes(p.id)} onPress={() => setSel(toggleId(sel, p.id))}
      main={p.name} sub={`${p.position}${p.team ? ` · ${p.team}` : ''}`} />
  );
  const pickRow = (p, sel, setSel) => (
    <Row key={p.id} id={`pick-pick-${p.id}`} selected={sel.includes(p.id)} onPress={() => setSel(toggleId(sel, p.id))} main={pickLabel(p)} />
  );
  const names = (list, ids) => ids.map((id) => list.find((x) => x.id === id)?.name || id);

  return (
    <SafeAreaView style={s.container}>
      <View style={s.header}>
        <Text style={s.title}>{title}</Text>
        <Text style={s.subtitle}>{steps[step]} · with {targetTeam?.name}</Text>
      </View>
      <LoadError message={loadError} onRetry={load} />
      {loading ? <ActivityIndicator color="#00D2FF" style={{ marginTop: 40 }} /> : (
        <ScrollView contentContainerStyle={s.body}>
          {step === 'their' && (
            <>
              <Text style={s.section}>Players you want</Text>
              {theirPlayers.map((p) => playerRow(p, theirSel, setTheirSel))}
              {isEdit && theirPicks.length > 0 && <Text style={s.section}>Their picks</Text>}
              {isEdit && theirPicks.map((p) => pickRow(p, theirPickSel, setTheirPickSel))}
            </>
          )}
          {step === 'mine' && (
            <>
              <Text style={s.section}>Players you give</Text>
              {myPlayers.map((p) => playerRow(p, mySel, setMySel))}
              <Text style={s.section}>Picks you give</Text>
              {myPicks.length === 0 ? <Text style={s.rowSub}>You have no picks to trade.</Text> : myPicks.map((p) => pickRow(p, myPickSel, setMyPickSel))}
            </>
          )}
          {step === 'review' && (
            <>
              <Text style={s.section}>You give</Text>
              <Text style={s.summary}>{[...names(myPlayers, mySel), ...myPickSel.map((id) => pickLabel(myPicks.find((p) => p.id === id) || {}))].join(', ') || 'nothing'}</Text>
              <Text style={s.section}>You get</Text>
              <Text style={s.summary}>{[...names(theirPlayers, theirSel), ...theirPickSel.map((id) => pickLabel(theirPicks.find((p) => p.id === id) || {}))].join(', ') || 'nothing'}</Text>
              {!isEdit && (
                <>
                  <Text style={s.section}>Optional message</Text>
                  <TextInput testID="trade-message" style={s.input} value={message} onChangeText={setMessage} multiline
                    placeholder="e.g. Been eyeing your depth all season" placeholderTextColor="#666" />
                </>
              )}
              <View style={{ height: 16 }} />
              <DeadlinePicker value={responseDeadline} onChange={setResponseDeadline} />
            </>
          )}
        </ScrollView>
      )}
      <View style={s.footer}>
        <TouchableOpacity testID="trade-back" style={[s.btn, s.ghost]} onPress={() => (step === 'their' ? navigation.goBack() : setStep(step === 'review' ? 'mine' : 'their'))}>
          <Text style={s.ghostText}>{step === 'their' ? 'Cancel' : 'Back'}</Text>
        </TouchableOpacity>
        {next ? (
          <TouchableOpacity testID="trade-next" style={[s.btn, s.primary]} onPress={() => setStep(next)}>
            <Text style={s.primaryText}>Next</Text>
          </TouchableOpacity>
        ) : (
          <TouchableOpacity testID="trade-send" disabled={sending || !canSend(totals)} style={[s.btn, s.primary, (sending || !canSend(totals)) && { opacity: 0.5 }]} onPress={send}>
            <Text style={s.primaryText}>{sending ? 'Sending…' : isEdit ? 'Send update' : mode === 'counter' ? 'Send counter' : 'Send proposal'}</Text>
          </TouchableOpacity>
        )}
      </View>
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#0A0A0A' },
  header: { padding: 20, paddingBottom: 8 },
  title: { fontSize: 22, fontWeight: '800', color: '#fff' },
  subtitle: { fontSize: 13, color: '#A1A1AA', marginTop: 4 },
  body: { padding: 16, paddingBottom: 32 },
  section: { color: '#A1A1AA', fontSize: 11, fontWeight: '700', letterSpacing: 1, textTransform: 'uppercase', marginTop: 12, marginBottom: 8 },
  row: { flexDirection: 'row', alignItems: 'center', padding: 12, marginBottom: 6, backgroundColor: '#141414', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)' },
  rowOn: { borderColor: '#00D2FF', backgroundColor: 'rgba(0,210,255,0.08)' },
  check: { color: '#00D2FF', width: 24, fontSize: 16 },
  rowMain: { color: '#fff', fontSize: 14, fontWeight: '600' },
  rowSub: { color: '#A1A1AA', fontSize: 11, marginTop: 2 },
  summary: { color: '#fff', fontSize: 14 },
  input: { backgroundColor: '#141414', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', color: '#fff', padding: 12, minHeight: 70, textAlignVertical: 'top' },
  footer: { flexDirection: 'row', gap: 10, padding: 16, borderTopWidth: 1, borderTopColor: 'rgba(255,255,255,0.1)' },
  btn: { flex: 1, paddingVertical: 14, borderRadius: 10, alignItems: 'center', borderWidth: 1 },
  primary: { backgroundColor: '#00D2FF', borderColor: '#00D2FF' },
  primaryText: { color: '#000', fontWeight: '800' },
  ghost: { borderColor: 'rgba(255,255,255,0.2)' },
  ghostText: { color: '#fff', fontWeight: '700' },
});
