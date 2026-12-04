import React, { useEffect, useMemo, useState } from 'react';
import { View, Text, ScrollView, TouchableOpacity, TextInput, StyleSheet, SafeAreaView, Alert, ActivityIndicator } from 'react-native';
import api from '../lib/api';
import { useAuth } from '../contexts/AuthContext';
import LoadError from '../components/LoadError';
import DeadlinePicker from '../components/DeadlinePicker';
import Chips from '../components/Chips';
import PickConditionsEditor from '../components/PickConditionsEditor';
import { loadFailure, showActionError } from '../lib/errors';
import {
  playerRows, pickRows, itemKey, itemLabel, toggleItem, setRecipient, dropTeam, retarget, canSend,
  buildTrade, buildCounter, buildMultiTrade, buildPickTrade, buildPickTradeEdit, itemsFromWire, tradeRoute,
  upgradesOut, incompleteUpgrades,
} from '../lib/tradeMaker';

// The mobile trade maker; the same builder as the web one:
//   teams -> assets from every team -> pick conditions -> review (message, respond-within).
// Several other teams make a multi-team trade. Modes (route.params.mode):
//   new      send a trade (route.params.targetTeamId optional)
//   counter  answer `trade` with a different offer
//   editPick change an in-draft pick trade that is waiting on you
// route.params.inDraft marks a trade started from the draft room.
export default function TradeMakerScreen({ route, navigation }) {
  const { mode = 'new', leagueId, targetTeamId, trade, inDraft = false } = route.params || {};
  const isEdit = mode === 'editPick';
  const isCounter = mode === 'counter';
  const { user } = useAuth();

  const [teams, setTeams] = useState([]);
  const [partnerIds, setPartnerIds] = useState(targetTeamId ? [targetTeamId] : []);
  const [assets, setAssets] = useState({});            // teamId -> { players, picks }
  const [items, setItems] = useState([]);
  const [rows, setRows] = useState([]);                // pick conditions
  const [scoring, setScoring] = useState(null);       // which stats the league tracks
  const [step, setStep] = useState(targetTeamId ? 'assets' : 'teams');
  const [activeTeam, setActiveTeam] = useState(null);
  const [message, setMessage] = useState('');
  const [responseDeadline, setResponseDeadline] = useState(trade?.deadline || 'indefinite');
  const [loadError, setLoadError] = useState(null);
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);

  const myTeam = teams.find((t) => t.owner_id === user?.id);
  const others = partnerIds.map((id) => teams.find((t) => t.id === id)).filter(Boolean);
  const allIds = myTeam ? [myTeam.id, ...partnerIds] : partnerIds;
  const inTrade = [myTeam, ...others].filter(Boolean);
  const nameOf = (id) => teams.find((t) => t.id === id)?.name || 'Team';
  const showConditions = mode === 'new' && !inDraft;
  const stepOrder = ['teams', 'assets', ...(showConditions ? ['conditions'] : []), 'review']
    .filter((x) => !(x === 'teams' && targetTeamId));

  const loadTeams = async () => {
    setLoading(true); setLoadError(null);
    try {
      const { data } = await api.get(`/teams?league_id=${leagueId}`);
      setTeams(data || []);
      // Player conditions only offer stats the league tracks; fine to go without.
      api.get(`/scoring/config?league_id=${leagueId}`).then((x) => setScoring(x.data)).catch(() => setScoring(null));
    } catch (e) { setLoadError(loadFailure(e, 'the teams')); }
    setLoading(false);
  };
  useEffect(() => { loadTeams(); }, []);

  // Load players and picks for every team that is in the trade.
  useEffect(() => {
    if (!myTeam) return;
    allIds.filter((id) => !assets[id]).forEach(async (id) => {
      const name = nameOf(id);
      try {
        const [r, k] = await Promise.all([
          api.get(`/roster/${id}/detail`).then((x) => x.data),
          api.get(`/teams/${id}/draft-picks`).then((x) => x.data).catch(() => []),
        ]);
        setAssets((prev) => ({ ...prev, [id]: { players: playerRows(r?.players, id, name), picks: pickRows(k, id, name) } }));
      } catch (e) { setLoadError(loadFailure(e, `${name}'s roster`)); }
    });
    if (!activeTeam) setActiveTeam(myTeam.id);
  }, [myTeam?.id, partnerIds.join(',')]);

  // Edit opens with the trade's current assets already chosen.
  useEffect(() => {
    if (!isEdit || !trade || !myTeam) return;
    setItems([
      ...itemsFromWire(trade.proposer_assets, trade.proposer_team_id, trade.receiver_team_id),
      ...itemsFromWire(trade.receiver_assets, trade.receiver_team_id, trade.proposer_team_id),
    ]);
  }, [isEdit, trade, myTeam?.id]);

  const togglePartner = (id) => {
    const next = partnerIds.includes(id) ? partnerIds.filter((x) => x !== id) : [...partnerIds, id];
    setPartnerIds(next);
    const ids = [myTeam.id, ...next];
    setItems((prev) => retarget(partnerIds.includes(id) ? dropTeam(prev, id) : prev, ids));
  };

  const pick = (item) => setItems((prev) => toggleItem(prev, item, allIds));
  const selected = (item) => items.some((i) => itemKey(i) === itemKey(item));
  const multi = partnerIds.length > 1;

  const tradePicks = items.filter((i) => i.kind === 'pick');
  const tradePlayers = items.filter((i) => i.kind === 'player');
  const otherPicks = Object.values(assets).flatMap((a) => a.picks).filter((p) => !selected(p));

  const send = async () => {
    if (sending) return;
    if (!canSend(items)) { Alert.alert('Add at least one player or pick'); return; }
    const route_ = tradeRoute({ mode, inDraft, partnerCount: partnerIds.length + 1, items });
    const unfinished = route_ === 'trade' || route_ === 'multi' ? incompleteUpgrades(rows) : 0;
    if (unfinished) { Alert.alert('Finish or remove your conditions', `${unfinished} condition(s) are missing something.`); return; }
    const target = others[0];
    setSending(true);
    try {
      if (route_ === 'editPick') {
        await api.post(`/drafts/${leagueId}/pick-trade/${trade.id}/edit`, buildPickTradeEdit({
          items, proposerTeamId: trade.proposer_team_id, receiverTeamId: trade.receiver_team_id, responseDeadline,
        }));
        Alert.alert('Trade updated', `Sent back to ${target.name} to accept.`);
      } else if (route_ === 'counter') {
        await api.post(`/trades/${trade.id}/respond`, buildCounter({ myTeamId: myTeam.id, items, message, responseDeadline }));
        Alert.alert('Counter offer sent', `${target.name} will see it in their trades.`);
      } else if (route_ === 'pickTrade') {
        await api.post(`/drafts/${leagueId}/propose-pick-trade`, buildPickTrade({ myTeam, targetTeam: target, items, responseDeadline }));
        Alert.alert('Pick trade proposed', `Waiting for ${target.name} to accept.`);
      } else if (route_ === 'multi') {
        await api.post('/trades/multi', buildMultiTrade({ leagueId, partnerIds: allIds, items, message, responseDeadline, pickUpgrades: upgradesOut(rows) }));
        Alert.alert(`${allIds.length}-team trade proposed`, `Awaiting ${allIds.length - 1} acceptance(s).`);
      } else {
        await api.post('/trades', buildTrade({
          leagueId, myTeamId: myTeam.id, targetTeamId: target.id, items, message, responseDeadline, pickUpgrades: upgradesOut(rows),
        }));
        Alert.alert(upgradesOut(rows).length ? 'Conditional trade proposed' : 'Trade proposed', `Sent to ${target.name}.`);
      }
      navigation.goBack();
    } catch (e) {
      showActionError(e, 'Could not send the trade');
    }
    setSending(false);
  };

  const title = { new: inDraft ? 'Draft room trade' : 'Propose a trade', counter: 'Counter offer', editPick: 'Edit pick trade' }[mode];
  const idx = stepOrder.indexOf(step);
  const next = stepOrder[idx + 1];
  const canNext = step === 'teams' ? partnerIds.length > 0 : step === 'assets' ? canSend(items) : true;

  const Row = ({ id, on, onPress, main, sub, children }) => (
    <View style={[s.row, on && s.rowOn]}>
      <TouchableOpacity testID={id} style={s.rowTop} onPress={onPress}>
        <Text style={s.check}>{on ? '✓' : '○'}</Text>
        <View style={{ flex: 1 }}>
          <Text style={s.rowMain}>{main}</Text>
          {sub ? <Text style={s.rowSub}>{sub}</Text> : null}
        </View>
      </TouchableOpacity>
      {children}
    </View>
  );

  const assetRow = (item) => {
    const on = selected(item);
    const mine = items.find((i) => itemKey(i) === itemKey(item));
    return (
      <Row key={itemKey(item)} id={`asset-${itemKey(item)}`} on={on} onPress={() => pick(item)}
        main={itemLabel(item)} sub={item.kind === 'player' ? `${item.position}${item.team ? ` · ${item.team}` : ''}` : null}>
        {on && allIds.length > 2 ? (
          <View style={s.recipient}>
            <Text style={s.rowSub}>Goes to</Text>
            <Chips testID={`to-${itemKey(item)}`}
              options={inTrade.filter((t) => t.id !== item.ownerTeamId).map((t) => ({ value: t.id, label: t.name }))}
              value={mine?.toTeamId} onChange={(v) => setItems((prev) => setRecipient(prev, itemKey(item), v))} />
          </View>
        ) : null}
      </Row>
    );
  };

  const summary = (list) => list.map(itemLabel).join(', ') || 'nothing';
  const active = assets[activeTeam];

  return (
    <SafeAreaView style={s.container}>
      <View style={s.header}>
        <Text style={s.title}>{title}</Text>
        <Text style={s.subtitle}>
          {step === 'teams' ? 'Choose who to trade with' : step === 'assets' ? 'Choose what moves' : step === 'conditions' ? 'Optional pick conditions' : 'Review'}
          {others.length ? ` · ${others.map((t) => t.name).join(', ')}` : ''}
        </Text>
      </View>
      <LoadError message={loadError} onRetry={loadTeams} />
      {loading ? <ActivityIndicator color="#00D2FF" style={{ marginTop: 40 }} /> : (
        <ScrollView contentContainerStyle={s.body}>
          {step === 'teams' && (
            <>
              <Text style={s.help}>Pick one team for a normal trade, or several for a multi-team trade.</Text>
              {teams.filter((t) => t.id !== myTeam?.id).map((t) => (
                <Row key={t.id} id={`trade-with-${t.id}`} on={partnerIds.includes(t.id)} onPress={() => togglePartner(t.id)} main={t.name} />
              ))}
            </>
          )}
          {step === 'assets' && (
            <>
              <Chips testID="team-tabs" options={inTrade.map((t) => ({ value: t.id, label: t.id === myTeam?.id ? `${t.name} (you)` : t.name }))}
                value={activeTeam} onChange={setActiveTeam} />
              {!active ? <ActivityIndicator color="#00D2FF" style={{ marginTop: 24 }} /> : (
                <>
                  <Text style={s.section}>Players</Text>
                  {active.players.map(assetRow)}
                  <Text style={s.section}>Draft picks</Text>
                  {active.picks.length === 0 ? <Text style={s.rowSub}>No picks to trade.</Text> : active.picks.map(assetRow)}
                </>
              )}
              {items.length > 0 && <Text style={s.help}>{items.length} asset(s) in the trade</Text>}
            </>
          )}
          {step === 'conditions' && (
            <PickConditionsEditor rows={rows} setRows={setRows} partners={inTrade} myTeamId={myTeam?.id}
              tradePicks={tradePicks} tradePlayers={tradePlayers} otherPicks={otherPicks} scoring={scoring} />
          )}
          {step === 'review' && (
            <>
              {inTrade.map((t) => (
                <View key={t.id} style={s.reviewTeam}>
                  <Text style={s.section}>{t.id === myTeam?.id ? 'You give' : `${t.name} gives`}</Text>
                  <Text style={s.summary}>{summary(items.filter((i) => i.ownerTeamId === t.id))}</Text>
                </View>
              ))}
              {upgradesOut(rows).length > 0 && <Text style={s.help}>{upgradesOut(rows).length} pick condition(s) attached</Text>}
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
        <TouchableOpacity testID="trade-back" style={[s.btn, s.ghost]} onPress={() => (idx <= 0 ? navigation.goBack() : setStep(stepOrder[idx - 1]))}>
          <Text style={s.ghostText}>{idx <= 0 ? 'Cancel' : 'Back'}</Text>
        </TouchableOpacity>
        {next ? (
          <TouchableOpacity testID="trade-next" disabled={!canNext} style={[s.btn, s.primary, !canNext && { opacity: 0.5 }]} onPress={() => setStep(next)}>
            <Text style={s.primaryText}>Next</Text>
          </TouchableOpacity>
        ) : (
          <TouchableOpacity testID="trade-send" disabled={sending || !canSend(items)} style={[s.btn, s.primary, (sending || !canSend(items)) && { opacity: 0.5 }]} onPress={send}>
            <Text style={s.primaryText}>{sending ? 'Sending…' : isEdit ? 'Send update' : isCounter ? 'Send counter' : 'Send proposal'}</Text>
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
  help: { color: '#A1A1AA', fontSize: 12, marginVertical: 8 },
  section: { color: '#A1A1AA', fontSize: 11, fontWeight: '700', letterSpacing: 1, textTransform: 'uppercase', marginTop: 12, marginBottom: 8 },
  row: { padding: 12, marginBottom: 6, backgroundColor: '#141414', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)' },
  rowOn: { borderColor: '#00D2FF', backgroundColor: 'rgba(0,210,255,0.08)' },
  rowTop: { flexDirection: 'row', alignItems: 'center' },
  recipient: { marginTop: 8, gap: 6 },
  check: { color: '#00D2FF', width: 24, fontSize: 16 },
  rowMain: { color: '#fff', fontSize: 14, fontWeight: '600' },
  rowSub: { color: '#A1A1AA', fontSize: 11, marginTop: 2 },
  reviewTeam: { marginBottom: 4 },
  summary: { color: '#fff', fontSize: 14 },
  input: { backgroundColor: '#141414', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', color: '#fff', padding: 12, minHeight: 70, textAlignVertical: 'top' },
  footer: { flexDirection: 'row', gap: 10, padding: 16, borderTopWidth: 1, borderTopColor: 'rgba(255,255,255,0.1)' },
  btn: { flex: 1, paddingVertical: 14, borderRadius: 10, alignItems: 'center', borderWidth: 1 },
  primary: { backgroundColor: '#00D2FF', borderColor: '#00D2FF' },
  primaryText: { color: '#000', fontWeight: '800' },
  ghost: { borderColor: 'rgba(255,255,255,0.2)' },
  ghostText: { color: '#fff', fontWeight: '700' },
});
