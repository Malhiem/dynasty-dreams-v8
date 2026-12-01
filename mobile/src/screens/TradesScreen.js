import React, { useState, useCallback } from 'react';
import { View, Text, FlatList, TouchableOpacity, StyleSheet, SafeAreaView, RefreshControl, Alert } from 'react-native';
import { useFocusEffect } from '@react-navigation/native';
import api from '../lib/api';
import { useAuth } from '../contexts/AuthContext';
import { useLeague } from '../contexts/LeagueContext';
import LoadError from '../components/LoadError';
import { loadFailure, showActionError } from '../lib/errors';
import { deadlineText, deadlineColor, deadlineLabel, sideText } from '../lib/tradeDeadline';

// Trades waiting on a response, sent by or to me, with the time left to answer.
// Mirrors the Trades screen on the web.
export default function TradesScreen({ navigation }) {
  const { user } = useAuth();
  const { leagueId } = useLeague();
  const me = user?.id || user?._id;
  const [rows, setRows] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [busy, setBusy] = useState(null);
  const [teams, setTeams] = useState([]);
  const [choosing, setChoosing] = useState(false);

  const fetchData = useCallback(async () => {
    if (!leagueId) { setLoading(false); return; }
    setLoadError(null);
    try {
      const [regular, picks, teamList] = await Promise.all([
        api.get('/trades', { params: { league_id: leagueId, status: 'proposed', my_trades: true } }),
        api.get(`/drafts/${leagueId}/pick-trades/pending`).catch(() => ({ data: { pending: [] } })),
        api.get(`/teams?league_id=${leagueId}`),
      ]);
      setTeams(teamList.data || []);
      const regularRows = (regular.data || []).map((t) => ({
        key: `t:${t.id || t._id}`, kind: 'regular', id: t.id || t._id,
        from: t.proposer_team_name, to: t.target_team_name,
        gives: sideText(t.assets_offered), gets: sideText(t.assets_requested),
        canRespond: t.target_owner_id === me, expiresAt: t.response_expires_at,
        deadline: t.response_deadline, message: t.message,
        proposerTeamId: t.proposer_team_id, targetTeamId: t.target_team_id,
      }));
      const pickRows = (picks.data?.pending || [])
        .filter((t) => t.involves_me && t.status === 'pending_acceptance')
        .map((t) => ({
          key: `p:${t.trade_id}`, kind: 'pick', id: t.trade_id,
          from: t.proposer_team_name, to: t.receiver_team_name,
          gives: sideText(t.proposer_assets), gets: sideText(t.receiver_assets),
          canRespond: !!t.can_respond, expiresAt: t.response_expires_at,
          deadline: t.response_deadline, revision: t.revision,
          proposerTeamId: t.proposer_team_id, targetTeamId: t.receiver_team_id,
          raw: { id: t.trade_id, proposer_team_id: t.proposer_team_id, receiver_team_id: t.receiver_team_id,
            proposer_assets: t.proposer_assets, receiver_assets: t.receiver_assets, deadline: t.response_deadline },
        }));
      setRows([...regularRows, ...pickRows]);
    } catch (e) {
      setLoadError(loadFailure(e, 'your trades'));
    }
    setLoading(false);
  }, [leagueId, me]);

  useFocusEffect(useCallback(() => { fetchData(); }, [fetchData]));

  const myTeam = teams.find((t) => t.owner_id === me);
  const otherTeams = teams.filter((t) => t.id !== myTeam?.id);

  const openMaker = (params) => navigation.navigate('TradeMaker', { leagueId, myTeam, ...params });
  const counter = (row) => {
    const other = teams.find((t) => t.id === row.proposerTeamId);
    if (other) openMaker({ mode: 'counter', targetTeam: other, trade: { id: row.id, deadline: row.deadline } });
  };
  const edit = (row) => {
    const otherId = row.proposerTeamId === myTeam?.id ? row.targetTeamId : row.proposerTeamId;
    const other = teams.find((t) => t.id === otherId);
    if (other) openMaker({ mode: 'editPick', targetTeam: other, trade: row.raw });
  };

  const respond = async (row, accept) => {
    setBusy(row.key);
    try {
      if (row.kind === 'pick') {
        await api.post(`/drafts/${leagueId}/pick-trade/${row.id}/${accept ? 'accept' : 'decline'}`);
      } else {
        await api.post(`/trades/${row.id}/respond`, { action: accept ? 'accept' : 'reject' });
      }
      Alert.alert(accept ? 'Trade accepted' : 'Trade declined');
      await fetchData();
    } catch (e) {
      showActionError(e, 'Could not answer the trade');
      fetchData(); // an expired trade drops off the list
    }
    setBusy(null);
  };

  return (
    <SafeAreaView style={s.container}>
      <LoadError message={loadError} onRetry={fetchData} />
      <FlatList
        data={rows}
        keyExtractor={(r) => r.key}
        ListHeaderComponent={<View style={s.header}><Text style={s.title}>TRADES</Text><Text style={s.subtitle}>{rows.length} waiting on a response</Text>
          {myTeam ? (
            <TouchableOpacity testID="propose-trade" style={s.propose} onPress={() => setChoosing(!choosing)}>
              <Text style={s.proposeText}>{choosing ? 'Choose a team to trade with' : '＋ Propose a trade'}</Text>
            </TouchableOpacity>
          ) : null}
          {choosing ? otherTeams.map((t) => (
            <TouchableOpacity key={t.id} testID={`trade-with-${t.id}`} style={s.teamRow}
              onPress={() => { setChoosing(false); openMaker({ mode: 'new', targetTeam: t }); }}>
              <Text style={s.teamName}>{t.name}</Text>
            </TouchableOpacity>
          )) : null}
        </View>}
        renderItem={({ item }) => (
          <View style={s.card} testID={`trade-${item.key}`}>
            <View style={s.topRow}>
              <Text style={s.teams}>{item.from} → {item.to}</Text>
              <Text style={s.role}>{item.canRespond ? 'Waiting on you' : 'You sent this'}</Text>
            </View>
            <Text style={s.detail}>{item.from} gives: {item.gives}</Text>
            <Text style={s.detail}>{item.to} gives: {item.gets}</Text>
            <Text style={[s.deadline, { color: deadlineColor(item.expiresAt) }]} testID={`trade-deadline-${item.key}`}>
              {deadlineText(item.expiresAt)}{item.expiresAt ? ` · ${deadlineLabel(item.deadline)} to answer` : ''}
            </Text>
            {item.canRespond ? (
              <View style={s.actions}>
                <TouchableOpacity testID={`trade-accept-${item.key}`} disabled={busy === item.key} style={[s.btn, s.accept]} onPress={() => respond(item, true)}>
                  <Text style={s.acceptText}>Accept</Text>
                </TouchableOpacity>
                {item.kind === 'regular' ? (
                  <TouchableOpacity testID={`trade-counter-${item.key}`} disabled={busy === item.key} style={[s.btn, s.decline]} onPress={() => counter(item)}>
                    <Text style={s.declineText}>Counter</Text>
                  </TouchableOpacity>
                ) : (
                  <TouchableOpacity testID={`trade-edit-${item.key}`} disabled={busy === item.key} style={[s.btn, s.decline]} onPress={() => edit(item)}>
                    <Text style={s.declineText}>Edit</Text>
                  </TouchableOpacity>
                )}
                <TouchableOpacity testID={`trade-decline-${item.key}`} disabled={busy === item.key} style={[s.btn, s.decline]} onPress={() => respond(item, false)}>
                  <Text style={s.declineText}>Decline</Text>
                </TouchableOpacity>
              </View>
            ) : null}
          </View>
        )}
        refreshControl={<RefreshControl refreshing={loading} onRefresh={fetchData} tintColor="#00D2FF" />}
        contentContainerStyle={s.list}
        ListEmptyComponent={<View style={s.empty}><Text style={s.emptyText}>{loading ? 'Loading...' : loadError ? '' : 'No trades waiting on a response'}</Text></View>}
      />
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#0A0A0A' },
  header: { padding: 20 },
  title: { fontSize: 22, fontWeight: '800', color: '#fff' },
  subtitle: { fontSize: 13, color: '#A1A1AA', marginTop: 4 },
  list: { paddingBottom: 20 },
  card: { marginHorizontal: 16, marginBottom: 8, backgroundColor: '#141414', borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)', borderRadius: 8, padding: 14 },
  topRow: { flexDirection: 'row', justifyContent: 'space-between', alignItems: 'center', marginBottom: 6 },
  teams: { color: '#fff', fontSize: 14, fontWeight: '700', flex: 1 },
  role: { color: '#00D2FF', fontSize: 11, fontWeight: '700' },
  detail: { color: '#A1A1AA', fontSize: 12, marginTop: 2 },
  deadline: { fontSize: 12, fontWeight: '700', marginTop: 8 },
  actions: { flexDirection: 'row', gap: 8, marginTop: 10 },
  btn: { flex: 1, paddingVertical: 10, borderRadius: 8, alignItems: 'center', borderWidth: 1 },
  accept: { backgroundColor: '#00D2FF', borderColor: '#00D2FF' },
  acceptText: { color: '#000', fontWeight: '800' },
  decline: { borderColor: 'rgba(255,255,255,0.2)' },
  declineText: { color: '#fff', fontWeight: '700' },
  propose: { marginTop: 12, paddingVertical: 12, borderRadius: 10, borderWidth: 1, borderColor: '#00D2FF', alignItems: 'center' },
  proposeText: { color: '#00D2FF', fontWeight: '800' },
  teamRow: { marginTop: 8, padding: 12, borderRadius: 8, backgroundColor: '#141414', borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)' },
  teamName: { color: '#fff', fontWeight: '600' },
  empty: { alignItems: 'center', paddingTop: 60 },
  emptyText: { color: '#A1A1AA' },
});
