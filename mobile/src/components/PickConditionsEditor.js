import React from 'react';
import { View, Text, TextInput, TouchableOpacity, StyleSheet } from 'react-native';
import Chips from './Chips';
import {
  UPGRADE_DIRECTIONS, metricsFor, metricMeta, changeSubject, changeMetric, changePlayer, newUpgradeRow, pickLabel, itemLabel,
} from '../lib/tradeMaker';

const SUBJECTS = [{ value: 'team', label: 'A team' }, { value: 'player', label: 'A player' }, { value: 'pick', label: 'The pick' }];
const OPERATORS = [{ value: 'gte', label: 'at least' }, { value: 'lte', label: 'at most' }, { value: 'eq', label: 'exactly' }];
const ROUNDS = Array.from({ length: 10 }, (_, i) => ({ value: i + 1, label: `Round ${i + 1}` }));

// Conditional pick changes: "if <something happens>, then <change a pick>".
// Same four actions and fields as the web Pick Upgrade editor.
export default function PickConditionsEditor({ rows, setRows, partners, tradePicks, tradePlayers, otherPicks, myTeamId, scoring }) {
  const update = (id, patch) => setRows(rows.map((r) => (r.id === id ? { ...r, ...patch } : r)));
  const remove = (id) => setRows(rows.filter((r) => r.id !== id));
  const teamOptions = partners.map((t) => ({ value: t.id, label: t.name }));
  const positionOf = (r) => (r.subject_type === 'player' ? tradePlayers.find((p) => p.id === r.player_id)?.position : undefined);
  const add = (direction) => setRows([...rows, newUpgradeRow(direction, { myTeamId, firstPickId: tradePicks[0]?.id })]);

  return (
    <View testID="pick-conditions">
      <Text style={s.help}>
        Change a pick only if something happens, e.g. "if my team wins the championship, my 2nd round pick becomes a 1st".
      </Text>
      {rows.map((r) => {
        const pos = positionOf(r);
        const meta = metricMeta(r.metric, r.subject_type, pos, scoring);
        const pickChoices = (r.action === 'add' ? otherPicks : tradePicks).map((p) => ({ value: p.id, label: pickLabel(p) }));
        return (
          <View key={r.id} style={s.card} testID={`condition-${r.id}`}>
            <View style={s.top}>
              <Text style={s.dir}>{UPGRADE_DIRECTIONS.find((d) => d.value === r.direction)?.label}</Text>
              <TouchableOpacity testID={`condition-remove-${r.id}`} onPress={() => remove(r.id)}><Text style={s.x}>Remove</Text></TouchableOpacity>
            </View>

            <Text style={s.label}>If</Text>
            <Chips testID={`subject-${r.id}`} options={SUBJECTS} value={r.subject_type} onChange={(v) => update(r.id, changeSubject(r, v, pos, scoring))} />
            {r.subject_type === 'team' && <Chips testID={`team-${r.id}`} options={teamOptions} value={r.team_id} onChange={(v) => update(r.id, { team_id: v })} />}
            {r.subject_type === 'player' && (tradePlayers.length === 0
              ? <Text style={s.help}>Add a player to the trade to use this.</Text>
              : <Chips testID={`player-${r.id}`} options={tradePlayers.map((p) => ({ value: p.id, label: p.name }))} value={r.player_id} onChange={(v) => update(r.id, changePlayer(r, v, tradePlayers.find((p) => p.id === v)?.position, scoring))} />)}
            <Chips testID={`metric-${r.id}`} options={metricsFor(r.subject_type, pos, scoring).map((m) => ({ value: m.value, label: m.label }))} value={r.metric} onChange={(v) => update(r.id, changeMetric(r, v, pos, scoring))} />
            {!meta.bool && (
              <View style={s.threshRow}>
                <Chips testID={`op-${r.id}`} options={OPERATORS} value={r.operator} onChange={(v) => update(r.id, { operator: v })} />
                <TextInput testID={`threshold-${r.id}`} style={s.input} keyboardType="numeric" value={String(r.threshold ?? '')}
                  onChangeText={(t) => update(r.id, { threshold: t.replace(/[^0-9.]/g, '') })} />
              </View>
            )}

            <Text style={s.label}>Then</Text>
            {pickChoices.length === 0
              ? <Text style={s.help}>{r.action === 'add' ? 'No other picks to add.' : 'Add a pick to the trade to use this.'}</Text>
              : <Chips testID={`pick-${r.id}`} options={pickChoices} value={r.pick_id} onChange={(v) => update(r.id, { pick_id: v })} />}
            {r.action === 'rewrite' ? (
              <Chips testID={`round-${r.id}`} options={ROUNDS} value={r.new_round} onChange={(v) => update(r.id, { new_round: v })} />
            ) : (
              <>
                <Text style={s.help}>{r.action === 'add' ? 'It moves to' : 'It goes back to'}</Text>
                <Chips testID={`to-${r.id}`} options={teamOptions} value={r.to_team_id} onChange={(v) => update(r.id, { to_team_id: v })} />
              </>
            )}
          </View>
        );
      })}
      <View style={s.adds}>
        {UPGRADE_DIRECTIONS.map((d) => (
          <TouchableOpacity key={d.value} testID={`add-condition-${d.value}`} style={s.addBtn} onPress={() => add(d.value)}>
            <Text style={s.addText}>＋ {d.label}</Text>
          </TouchableOpacity>
        ))}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  help: { color: '#A1A1AA', fontSize: 12, marginVertical: 6 },
  card: { backgroundColor: '#141414', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)', padding: 12, marginBottom: 10, gap: 8 },
  top: { flexDirection: 'row', justifyContent: 'space-between' },
  dir: { color: '#fff', fontWeight: '800' },
  x: { color: '#FF4D4F', fontWeight: '700', fontSize: 12 },
  label: { color: '#A1A1AA', fontSize: 11, fontWeight: '700', letterSpacing: 1, textTransform: 'uppercase', marginTop: 4 },
  threshRow: { gap: 8 },
  input: { backgroundColor: '#0A0A0A', borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', color: '#fff', padding: 10, width: 120 },
  adds: { flexDirection: 'row', flexWrap: 'wrap', gap: 8, marginTop: 4 },
  addBtn: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 8, borderWidth: 1, borderColor: '#00D2FF' },
  addText: { color: '#00D2FF', fontSize: 12, fontWeight: '700' },
});
