import React, { useState, useEffect } from 'react';
import { View, Text, FlatList, StyleSheet, SafeAreaView, RefreshControl, TouchableOpacity, Alert } from 'react-native';
import api from '../lib/api';
import { useLeague } from '../contexts/LeagueContext';
import LeagueSwitcher from '../components/LeagueSwitcher';
import LoadError from '../components/LoadError';
import { loadFailure, showActionError } from '../lib/errors';
import { leagueCapEnabled, salaryByPlayer, formatMillions } from '../lib/cap';
import TeamCapCard from '../components/TeamCapCard';
import RetentionPicker from '../components/RetentionPicker';
import { useAuth } from '../contexts/AuthContext';
import TeamLogoUploader from '../components/TeamLogoUploader';
import BullhornButton from '../components/BullhornButton';
import PickBlockSelector from '../components/PickBlockSelector';
import { useSocket } from '../hooks/useSocket';
import { pickRows } from '../lib/tradeMaker';
import { listingFor, listedIds, listingBody } from '../lib/tradeBlock';
import TeamSwitcher from '../components/TeamSwitcher';
import CommissionerBar from '../components/CommissionerBar';
import PlayerActionSheet from '../components/PlayerActionSheet';
import FreeAgentPicker from '../components/FreeAgentPicker';
import CommissionerTrades from '../components/CommissionerTrades';
import { isLeagueManager, moveTargets, saveMovedPlayer, dropPlayer, addPlayer } from '../lib/commissioner';

export default function RosterScreen({ navigation }) {
  const { user } = useAuth();
  const { leagueId, league } = useLeague();
  const [team, setTeam] = useState(null);
  const [roster, setRoster] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState(null);
  const [capEnabled, setCapEnabled] = useState(false);
  const [compliance, setCompliance] = useState(null);
  const [salaries, setSalaries] = useState({});
  const [retention, setRetention] = useState('no_preference');
  const [savingRetention, setSavingRetention] = useState(false);
  // Your team's trade block listings and the draft picks you hold (for the bullhorns).
  const [blockItems, setBlockItems] = useState([]);
  const [picks, setPicks] = useState([]);
  const [blockBusy, setBlockBusy] = useState(null);
  // Commissioner mode: league managers can look at any team and act on its behalf (moves, drops, adds, pending trades).
  const [teams, setTeams] = useState([]);
  const [viewId, setViewId] = useState(null);
  const [commissionerMode, setCommissionerMode] = useState(false);
  const [sheetPlayer, setSheetPlayer] = useState(null);
  const [pickerOpen, setPickerOpen] = useState(false);
  const [actionBusy, setActionBusy] = useState(false);
  const canCommission = isLeagueManager(league, user);
  const myTeam = teams.find(t => t.owner_id === user?.id) || null;
  const isOwn = !!team && team.id === myTeam?.id;
  const editing = commissionerMode && canCommission;

  const fetchRoster = async (forTeamId = viewId) => {
    setLoadError(null);
    try {
      if (leagueId) {
        // "No cap, no salaries": cap figures only exist for leagues with a cap.
        const cap = leagueCapEnabled(league);
        const { data: all } = await api.get(`/teams?league_id=${leagueId}`);
        setTeams(all);
        const mine = all.find(t => t.owner_id === user?.id);
        const shown = (forTeamId && all.find(t => t.id === forTeamId)) || mine;
        if (shown) {
          const own = shown.id === mine?.id;
          setTeam(shown);
          setViewId(shown.id);
          setCapEnabled(cap && own);   // cap card, salaries and retention are your own team's
          setRetention(shown.salary_retention_pref || 'no_preference');
          const { data } = await api.get(`/roster/${shown.id}`);
          setRoster(data.players || []);
          loadBlock(shown);
          if (cap && own) {
            try {
              const [comp, detail] = await Promise.all([
                api.get(`/teams/${shown.id}/compliance`),
                api.get(`/roster/${shown.id}/detail`),
              ]);
              setCompliance(comp.data);
              setSalaries(salaryByPlayer(detail.data, true));
            } catch (e) {
              setLoadError(loadFailure(e, 'salary cap details'));
            }
          } else {
            setCompliance(null);
            setSalaries({});
          }
        }
      }
    } catch (e) { setLoadError(loadFailure(e, 'your roster')); }
    setLoading(false);
  };

  useEffect(() => { setTeam(null); setViewId(null); setCommissionerMode(false); setRoster([]); setCompliance(null); setSalaries({}); setBlockItems([]); setPicks([]); fetchRoster(null); }, [leagueId]);

  const selectTeam = (id) => { setViewId(id); setRoster([]); setBlockItems([]); setPicks([]); fetchRoster(id); };
  const changeMode = (on) => {
    setCommissionerMode(on);
    if (!on && myTeam && viewId !== myTeam.id) selectTeam(myTeam.id);   // back to your own team when you switch it off
  };

  // Commissioner actions, applied to the team on screen. The server checks the role and logs each one.
  const runAction = async (fn, failTitle) => {
    setActionBusy(true);
    try { await fn(); await fetchRoster(team.id); return true; }
    catch (e) { showActionError(e, failTitle); return false; }
    finally { setActionBusy(false); }
  };
  const move = async (target) => {
    const player = sheetPlayer;
    const ok = await runAction(async () => {
      const warnings = await saveMovedPlayer(api, team.id, player, target.key);
      if (warnings.length) Alert.alert('Moved, with a note', warnings.join('\n'));
    }, `Could not move ${player.name}`);
    if (ok) setSheetPlayer(null);
  };
  const drop = () => {
    const player = sheetPlayer;
    Alert.alert(`Drop ${player.name}?`, `This drops ${player.name} from ${team.name}${isOwn ? '' : ' on the owner\'s behalf. The owner is told and it is logged'}.`, [
      { text: 'No', style: 'cancel' },
      { text: 'Drop', style: 'destructive', onPress: async () => {
        const ok = await runAction(() => dropPlayer(api, team.id, player.player_id, isOwn), `Could not drop ${player.name}`);
        if (ok) setSheetPlayer(null);
      } },
    ]);
  };
  const addFreeAgent = (fa) => Alert.alert(`Add ${fa.name}?`, `Add ${fa.name} to ${team.name}${isOwn ? '' : ' on the owner\'s behalf. The owner is told and it is logged'}.`, [
    { text: 'No', style: 'cancel' },
    { text: 'Add', onPress: async () => {
      const ok = await runAction(() => addPlayer(api, team.id, fa._id, isOwn), `Could not add ${fa.name}`);
      if (ok) setPickerOpen(false);
    } },
  ]);

  // The bullhorns are your own team's: listings and picks come from the server for this team.
  const loadBlock = async (t = team) => {
    if (!t) return;
    try {
      const [block, held] = await Promise.all([
        api.get(`/trade-block?league_id=${leagueId}&team_id=${t.id}`).then((x) => x.data),
        api.get(`/teams/${t.id}/draft-picks`).then((x) => x.data).catch(() => []),
      ]);
      setBlockItems(Array.isArray(block) ? block : (block?.items || []));
      setPicks(pickRows(held, t.id, t.name));
    } catch (e) { console.warn('[load trade block]', e?.response?.data || e?.message); }
  };
  useSocket(leagueId ? `league_${leagueId}` : null, { trade_block_changed: () => loadBlock() });

  // Bullhorn: list the asset if it is not on the block, take it off if it is.
  const toggleBlock = async (kind, id, label) => {
    if (!team || !isOwn || blockBusy) return;   // the trade block belongs to the team's owner, even in commissioner mode
    setBlockBusy(String(id));
    try {
      const existing = listingFor(blockItems, team.id, kind, id);
      if (existing) await api.delete(`/trade-block/${existing._id}`);
      else await api.post('/trade-block', listingBody(kind, id, { leagueId, teamId: team.id }));
      await loadBlock();
    } catch (e) {
      showActionError(e, `Could not update the trade block for ${label}`);
    }
    setBlockBusy(null);
  };
  const listedPlayers = listedIds(blockItems, team?.id, 'player');
  const listedPicks = listedIds(blockItems, team?.id, 'pick');

  const updateRetention = async (next) => {
    if (!team || !isOwn || savingRetention) return;
    const prev = retention;
    setRetention(next);
    setSavingRetention(true);
    try {
      await api.put(`/teams/${team.id}/trade-block-preference`, { preference: next });
    } catch (e) {
      setRetention(prev);
      showActionError(e, 'Could not update salary retention');
    }
    setSavingRetention(false);
  };

  return (
    <SafeAreaView style={s.container}>
      <LeagueSwitcher />
      {canCommission ? <CommissionerBar on={commissionerMode} onChange={changeMode} teamName={team?.name} viewingOther={!!team && !isOwn} /> : null}
      {editing ? <TeamSwitcher teams={teams} activeId={team?.id} myTeamId={myTeam?.id} onSelect={selectTeam} /> : null}
      <View style={s.header}>
        {team ? (
          <TeamLogoUploader
            teamId={team.id}
            name={team.name}
            abbr={team.logo_abbr}
            logo={team.logo_url}
            size="lg"
            onChange={(newLogo) => setTeam(prev => prev ? { ...prev, logo_url: newLogo } : prev)}
          />
        ) : null}
        <View style={s.headerInfo}>
          <Text style={s.title}>{team ? team.name : 'My Roster'}</Text>
          <Text style={s.subtitle}>{roster.length} players</Text>
        </View>
      </View>

      <View style={s.proStrip}>
        <TouchableOpacity
          testID="goto-projections"
          style={[s.proBtn, { borderColor: '#FFB020' }]}
          onPress={() => navigation.navigate('Projections', { leagueId: team?.league_id })}
        >
          <Text style={[s.proBtnText, { color: '#FFB020' }]}>📈 Projections</Text>
        </TouchableOpacity>
      </View>
      <View style={s.proStrip}>
        <TouchableOpacity testID="goto-trade-block" style={[s.proBtn, { borderColor: '#A1A1AA' }]} onPress={() => navigation.navigate('TradeBlock')}>
          <Text style={[s.proBtnText, { color: '#fff' }]}>🔄 Trade Block</Text>
        </TouchableOpacity>
        <TouchableOpacity testID="goto-trades" style={[s.proBtn, { borderColor: '#00D2FF' }]} onPress={() => navigation.navigate('Trades')}>
          <Text style={[s.proBtnText, { color: '#00D2FF' }]}>🤝 My Trades</Text>
        </TouchableOpacity>
        <TouchableOpacity testID="goto-waivers" style={[s.proBtn, { borderColor: '#A1A1AA' }]} onPress={() => navigation.navigate('Waivers')}>
          <Text style={[s.proBtnText, { color: '#fff' }]}>📋 Waivers</Text>
        </TouchableOpacity>
        {capEnabled ? (
          <TouchableOpacity testID="goto-salary-cap" style={[s.proBtn, { borderColor: '#34C759' }]} onPress={() => navigation.navigate('SalaryCap')}>
            <Text style={[s.proBtnText, { color: '#34C759' }]}>💰 Salary Cap</Text>
          </TouchableOpacity>
        ) : null}
      </View>
      <LoadError message={loadError} onRetry={() => fetchRoster()} />
      <FlatList
        data={roster}
        ListHeaderComponent={(
          <View>
            {editing && team ? (
              <>
                <CommissionerTrades leagueId={leagueId} teamId={team.id} teamName={team.name} />
                <TouchableOpacity testID="commissioner-add-player" style={s.addBtn} onPress={() => setPickerOpen(true)}>
                  <Text style={s.addText}>＋ Add a free agent to {team.name}</Text>
                </TouchableOpacity>
              </>
            ) : null}
            {capEnabled ? (
              <>
                <TeamCapCard compliance={compliance} />
                {team ? <RetentionPicker value={retention} onChange={updateRetention} disabled={savingRetention} /> : null}
              </>
            ) : null}
          </View>
        )}
        keyExtractor={item => item.player_id}
        renderItem={({ item }) => (
          <TouchableOpacity
            testID={`roster-row-${item.player_id}`}
            activeOpacity={editing ? 0.6 : 1}
            disabled={!editing}
            onPress={() => setSheetPlayer(item)}
            style={s.row}
          >
            <View style={s.posBadge}><Text style={s.posText}>{item.position}</Text></View>
            <View style={s.info}>
              <Text style={s.name}>{item.name}</Text>
              <Text style={s.meta}>{item.nhl_team} · {item.games_played}GP {item.goals}G {item.assists}A</Text>
            </View>
            <BullhornButton
              testID={`roster-bullhorn-${item.player_id}`}
              active={listedPlayers.has(String(item.player_id))}
              busy={blockBusy === String(item.player_id)}
              disabled={!!blockBusy || !isOwn}
              label={item.name}
              onPress={() => toggleBlock('player', item.player_id, item.name)}
            />
            {capEnabled && salaries[String(item.player_id)] != null ? (
              <View style={s.salaryCol} testID="roster-salary">
                <Text style={s.salaryVal}>{formatMillions(salaries[String(item.player_id)])}</Text>
                <Text style={s.fptsLabel}>SALARY</Text>
              </View>
            ) : null}
            <View style={s.fptsCol}>
              <Text style={s.fptsVal}>{item.fantasy_points?.toFixed(1) || '—'}</Text>
              <Text style={s.fptsLabel}>FPTS</Text>
            </View>
          </TouchableOpacity>
        )}
        ListFooterComponent={team ? (
          <PickBlockSelector
            picks={picks}
            listed={listedPicks}
            busy={blockBusy}
            onToggle={(p) => toggleBlock('pick', p.id, `${p.year} round ${p.round}`)}
            readOnly={!isOwn}
          />
        ) : null}
        refreshControl={<RefreshControl refreshing={loading} onRefresh={() => fetchRoster()} tintColor="#00D2FF" />}
        ListEmptyComponent={<View style={s.empty}><Text style={s.emptyText}>{loading ? 'Loading...' : loadError ? '' : 'Empty roster'}</Text></View>}
        contentContainerStyle={s.list}
      />
      <PlayerActionSheet
        player={editing ? sheetPlayer : null}
        targets={sheetPlayer ? moveTargets(league, sheetPlayer) : []}
        busy={actionBusy}
        onMove={move}
        onDrop={drop}
        onClose={() => setSheetPlayer(null)}
      />
      <FreeAgentPicker
        visible={pickerOpen && editing}
        leagueId={leagueId}
        teamName={team?.name}
        busy={actionBusy}
        onPick={addFreeAgent}
        onClose={() => setPickerOpen(false)}
      />
    </SafeAreaView>
  );
}

const s = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#0A0A0A' },
  header: {
    padding: 20, borderBottomWidth: 1, borderBottomColor: 'rgba(255,255,255,0.1)',
    flexDirection: 'row', alignItems: 'center', gap: 16,
  },
  headerInfo: { flex: 1 },
  title: { fontSize: 24, fontWeight: '800', color: '#fff' },
  subtitle: { fontSize: 13, color: '#A1A1AA', marginTop: 4 },
  list: { padding: 8 },
  row: { flexDirection: 'row', alignItems: 'center', padding: 12, borderBottomWidth: 1, borderBottomColor: 'rgba(255,255,255,0.05)' },
  posBadge: { width: 36, height: 36, borderRadius: 8, backgroundColor: '#00D2FF20', alignItems: 'center', justifyContent: 'center' },
  posText: { color: '#00D2FF', fontSize: 12, fontWeight: '700' },
  info: { flex: 1, marginLeft: 12 },
  name: { color: '#fff', fontSize: 14, fontWeight: '600' },
  meta: { color: '#A1A1AA', fontSize: 11, marginTop: 2 },
  fptsCol: { alignItems: 'center', minWidth: 44 },
  salaryCol: { alignItems: 'center', marginRight: 14 },
  salaryVal: { color: '#fff', fontSize: 13, fontWeight: '700' },
  fptsVal: { color: '#00D2FF', fontSize: 16, fontWeight: '800' },
  fptsLabel: { color: '#A1A1AA', fontSize: 9, letterSpacing: 1 },
  proStrip: { flexDirection: 'row', gap: 8, padding: 10, borderBottomWidth: 1, borderBottomColor: 'rgba(255,255,255,0.05)' },
  proBtn: { flex: 1, borderWidth: 1, borderRadius: 10, paddingVertical: 8, alignItems: 'center', backgroundColor: 'rgba(255,255,255,0.03)' },
  proBtnText: { fontSize: 12, fontWeight: '700' },
  addBtn: { marginHorizontal: 10, marginTop: 8, paddingVertical: 10, alignItems: 'center', borderRadius: 10, borderWidth: 1, borderStyle: 'dashed', borderColor: 'rgba(251,191,36,0.6)' },
  addText: { color: '#FBBF24', fontSize: 13, fontWeight: '700' },
  empty: { alignItems: 'center', paddingTop: 60 },
  emptyText: { color: '#A1A1AA' },
});
