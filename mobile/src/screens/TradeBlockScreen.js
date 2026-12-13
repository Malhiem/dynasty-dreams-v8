import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { View, Text, ScrollView, TouchableOpacity, StyleSheet, SafeAreaView, RefreshControl } from 'react-native';
import api from '../lib/api';
import { useLeague } from '../contexts/LeagueContext';
import { useAuth } from '../contexts/AuthContext';
import { useSocket } from '../hooks/useSocket';
import { formatMillions, retentionOption, leagueCapEnabled } from '../lib/cap';
import { groupByTeam, listedPickName, retainedLine, retentionHeadline } from '../lib/tradeBlock';
import LeagueSwitcher from '../components/LeagueSwitcher';
import LoadError from '../components/LoadError';
import { loadFailure } from '../lib/errors';

// The league's trade block: every team's listed players and picks, plus (cap leagues only) a Retention tab with
// each team's retention stance and the salary it has retained in trades.
export default function TradeBlockScreen() {
  const { leagueId, league } = useLeague();
  const { user } = useAuth();
  const capEnabled = leagueCapEnabled(league);
  const [tab, setTab] = useState('block');
  const [items, setItems] = useState([]);
  const [retention, setRetention] = useState(null);
  const [myTeamId, setMyTeamId] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);

  const fetchData = useCallback(async () => {
    if (!leagueId) { setLoading(false); return; }
    setLoadError(null);
    try {
      const [block, teams] = await Promise.all([
        api.get(`/trade-block?league_id=${leagueId}`).then((x) => x.data),
        api.get(`/teams?league_id=${leagueId}`).then((x) => x.data).catch(() => []),
      ]);
      setItems(Array.isArray(block) ? block : (block?.items || []));
      setMyTeamId(teams.find((t) => t.owner_id === user?.id)?.id || null);
      if (capEnabled) {
        try { setRetention((await api.get(`/leagues/${leagueId}/trade-block/retention`)).data); }
        catch (e) { setLoadError(loadFailure(e, 'salary retention')); }
      } else {
        setRetention(null);
      }
    } catch (e) { setLoadError(loadFailure(e, 'the trade block')); }
    setLoading(false);
  }, [leagueId, capEnabled, user?.id]);

  useEffect(() => { setLoading(true); fetchData(); }, [fetchData]);
  useEffect(() => { if (!capEnabled && tab === 'retention') setTab('block'); }, [capEnabled, tab]);
  useSocket(leagueId ? `league_${leagueId}` : null, { trade_block_changed: fetchData });

  const teams = useMemo(() => groupByTeam(items, myTeamId), [items, myTeamId]);
  const playerCount = items.filter((i) => i.item_type !== 'pick').length;
  const pickCount = items.length - playerCount;

  return (
    <SafeAreaView style={s.container}>
      <LeagueSwitcher />
      <View style={s.header}>
        <Text style={s.title}>TRADE BLOCK</Text>
        <Text style={s.subtitle} testID="trade-block-count">{playerCount} player{playerCount === 1 ? '' : 's'} · {pickCount} pick{pickCount === 1 ? '' : 's'} available</Text>
      </View>
      {capEnabled ? (
        <View style={s.tabs}>
          {[['block', 'On the block'], ['retention', 'Salary retention']].map(([key, label]) => (
            <TouchableOpacity key={key} testID={`trade-block-tab-${key}`} onPress={() => setTab(key)} style={[s.tab, tab === key && s.tabOn]}>
              <Text style={[s.tabText, tab === key && s.tabTextOn]}>{label}</Text>
            </TouchableOpacity>
          ))}
        </View>
      ) : null}
      <LoadError message={loadError} onRetry={fetchData} />
      <ScrollView
        contentContainerStyle={s.list}
        refreshControl={<RefreshControl refreshing={loading} onRefresh={fetchData} tintColor="#00D2FF" />}
      >
        {tab === 'retention' && capEnabled ? (
          <RetentionTab data={retention} myTeamId={myTeamId} loading={loading} loadError={loadError} />
        ) : teams.length === 0 ? (
          <View style={s.empty}><Text style={s.emptyText}>{loading ? 'Loading...' : loadError ? '' : 'Nothing is on the trade block yet'}</Text></View>
        ) : teams.map((t) => <TeamBlock key={t.teamId || t.name} team={t} />)}
      </ScrollView>
    </SafeAreaView>
  );
}

function TeamBlock({ team }) {
  return (
    <View style={s.team} testID={`trade-block-team-${team.teamId}`}>
      <Text style={s.teamName}>{team.name}{team.mine ? '  · you' : ''}</Text>
      {team.players.map((item) => (
        <View key={item._id} style={s.card} testID={`trade-block-player-${item._id}`}>
          <View style={s.row}>
            <View style={s.avatar}><Text style={s.avatarText}>{item.nhl_team || item.position?.[0]}</Text></View>
            <View style={s.info}>
              <Text style={s.name}>{item.name}</Text>
              <Text style={s.meta}>{item.position} · {item.nhl_team}{item.points > 0 ? ` · ${item.points} pts` : ''}{item.draft_only ? ' · draft only' : ''}</Text>
              <View style={s.tagsRow}>{(item.looking_for || []).map((t, i) => <View key={i} style={s.tag}><Text style={s.tagText}>{t}</Text></View>)}</View>
            </View>
            <View style={s.ownerCol}>
              {/* The server only sends aav for cap leagues: no cap, no salaries. */}
              {item.aav != null ? <Text style={s.aav} testID="trade-block-aav">{formatMillions(item.aav)}</Text> : null}
              {item.aav != null && item.salary_retention_pref ? (
                <Text style={[s.retention, { color: retentionOption(item.salary_retention_pref).color }]}>
                  Retention {retentionOption(item.salary_retention_pref).short}
                </Text>
              ) : null}
            </View>
          </View>
        </View>
      ))}
      {team.picks.map((item) => (
        <View key={item._id} style={s.card} testID={`trade-block-pick-${item._id}`}>
          <View style={s.row}>
            <View style={[s.avatar, s.pickAvatar]}><Text style={s.avatarText}>PICK</Text></View>
            <View style={s.info}>
              <Text style={s.name}>{listedPickName(item)}</Text>
              <Text style={s.meta}>Draft pick{item.draft_only ? ' · draft only' : ''}</Text>
              <View style={s.tagsRow}>{(item.looking_for || []).map((t, i) => <View key={i} style={s.tag}><Text style={s.tagText}>{t}</Text></View>)}</View>
            </View>
          </View>
        </View>
      ))}
    </View>
  );
}

function RetentionTab({ data, myTeamId, loading, loadError }) {
  if (!data) return <View style={s.empty}><Text style={s.emptyText}>{loading ? 'Loading...' : loadError ? '' : 'No retention information'}</Text></View>;
  if (!data.teams?.length) return <View style={s.empty}><Text style={s.emptyText}>No retention information</Text></View>;
  return (
    <View>
      {data.retention_enabled === false ? <Text style={s.note} testID="retention-disabled">Salary retention is turned off in this league.</Text> : null}
      {data.teams.map((t) => {
        const pref = retentionOption(t.preference);
        return (
          <View key={t.team_id} style={s.team} testID={`retention-team-${t.team_id}`}>
            <View style={s.retHead}>
              <Text style={s.teamName}>{t.team_name}{t.team_id === myTeamId ? '  · you' : ''}</Text>
              <Text style={[s.pref, { color: pref.color, borderColor: pref.color }]}>{pref.label}</Text>
            </View>
            <Text style={s.retTotal}>{retentionHeadline(t)}</Text>
            {t.retained.map((e, i) => (
              <Text key={`${e.player_id}-${i}`} style={s.retLine} testID={`retained-${t.team_id}-${i}`}>{retainedLine(e)}</Text>
            ))}
          </View>
        );
      })}
    </View>
  );
}

const s = StyleSheet.create({
  ownerCol: { alignItems: 'flex-end' },
  aav: { color: '#fff', fontSize: 12, fontWeight: '700', marginTop: 2 },
  retention: { fontSize: 10, marginTop: 2 },
  container: { flex: 1, backgroundColor: '#0A0A0A' },
  header: { padding: 20, paddingBottom: 10 },
  title: { fontSize: 22, fontWeight: '800', color: '#fff' },
  subtitle: { fontSize: 13, color: '#A1A1AA', marginTop: 4 },
  tabs: { flexDirection: 'row', marginHorizontal: 16, marginBottom: 8, gap: 8 },
  tab: { flex: 1, paddingVertical: 9, alignItems: 'center', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.12)' },
  tabOn: { borderColor: '#00D2FF', backgroundColor: 'rgba(0,210,255,0.1)' },
  tabText: { color: '#A1A1AA', fontSize: 13, fontWeight: '700' },
  tabTextOn: { color: '#00D2FF' },
  list: { paddingBottom: 30 },
  team: { marginBottom: 12 },
  teamName: { color: '#fff', fontSize: 14, fontWeight: '800', marginHorizontal: 16, marginTop: 6, marginBottom: 8 },
  card: { marginHorizontal: 16, marginBottom: 8, backgroundColor: '#141414', borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)', borderRadius: 8, padding: 14 },
  row: { flexDirection: 'row', alignItems: 'flex-start' },
  avatar: { width: 44, height: 44, borderRadius: 10, backgroundColor: '#1A1A1A', alignItems: 'center', justifyContent: 'center' },
  pickAvatar: { backgroundColor: 'rgba(251,191,36,0.12)' },
  avatarText: { color: '#00D2FF', fontSize: 12, fontWeight: '800' },
  info: { flex: 1, marginLeft: 12 },
  name: { color: '#fff', fontSize: 15, fontWeight: '700' },
  meta: { color: '#A1A1AA', fontSize: 11, marginTop: 3 },
  tagsRow: { flexDirection: 'row', flexWrap: 'wrap', gap: 6, marginTop: 8 },
  tag: { backgroundColor: '#1A1A1A', paddingHorizontal: 8, paddingVertical: 3, borderRadius: 4 },
  tagText: { color: '#A1A1AA', fontSize: 10 },
  retHead: { flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', marginRight: 16 },
  pref: { fontSize: 10, fontWeight: '700', borderWidth: 1, borderRadius: 6, paddingHorizontal: 6, paddingVertical: 2, marginTop: 6, marginBottom: 8 },
  retTotal: { color: '#A1A1AA', fontSize: 12, marginHorizontal: 16, marginBottom: 6 },
  retLine: { color: '#fff', fontSize: 12, marginHorizontal: 16, marginBottom: 4, paddingLeft: 10, borderLeftWidth: 2, borderLeftColor: 'rgba(251,191,36,0.6)' },
  note: { color: '#FBBF24', fontSize: 12, marginHorizontal: 16, marginBottom: 10 },
  empty: { alignItems: 'center', paddingTop: 60 },
  emptyText: { color: '#A1A1AA' },
});
