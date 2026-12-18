import React, { useState } from 'react';
import { View, Text, TextInput, TouchableOpacity, Modal, ScrollView, ActivityIndicator, Alert, StyleSheet } from 'react-native';
import api from '../lib/api';
import Chips from './Chips';
import { errorMessage } from '../lib/errors';
import {
  describeEntry, categoryLabel, resultFor, previewScores, startingForm, buildAdjustment, canSubmit, canAdjust, isCategoryMatchup,
} from '../lib/scoreAdjustment';

// Transparency strip for a closed matchup: everyone sees when a result was
// changed after the week closed (by an NHL stat correction or by the
// commissioner, with every adjustment and its reason). The commissioner also
// gets "Adjust score".
export default function ScoreAdjustmentNotice({ matchup, league, userId, onChanged }) {
  const [open, setOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const info = matchup?.intervention;
  const editable = canAdjust(league, userId, matchup);
  if (!info && !editable) return null;
  const home = matchup.home_team_name || 'Home';
  const away = matchup.away_team_name || 'Away';
  const byCommissioner = Boolean(info) && (info.adjusted || (info.history || []).length > 0);

  return (
    <View testID={`score-adjustment-${matchup._id}`}>
      {info && (
        <View style={[s.strip, byCommissioner ? s.strip_commissioner : s.strip_nhl]}>
          <TouchableOpacity onPress={() => setOpen(!open)} accessibilityRole="button" testID={`score-adjustment-toggle-${matchup._id}`}>
            <Text style={[s.headline, byCommissioner ? s.headline_commissioner : s.headline_nhl]}>
              {byCommissioner ? 'Score changed by the commissioner after the week closed' : 'Re-scored after an NHL stat correction'}  {open ? '▴' : '▾'}
            </Text>
          </TouchableOpacity>
          {open && (
            <View style={s.details}>
              {info.rescored && (
                <Text style={s.body}>Recalculated {info.rescore_count > 1 ? `${info.rescore_count} times` : 'once'} from the latest official stats.</Text>
              )}
              {(info.adjusted_categories || []).length > 0 && (
                <Text style={s.body}>Stats adjusted in: {info.adjusted_categories.map(categoryLabel).join(', ')}.</Text>
              )}
              {(info.overridden_categories || []).length > 0 && (
                <Text style={s.body}>Awarded by the commissioner: {info.overridden_categories.map(categoryLabel).join(', ')} (the stats shown are the real ones).</Text>
              )}
              {(info.history || []).map((e, i) => (
                <View key={i} style={s.entry}>
                  <Text style={s.reason}>{e.reason}</Text>
                  <Text style={s.body}>{describeEntry(e, home, away).join(' · ')}</Text>
                  <Text style={s.meta}>{e.by}{e.at ? ` · ${new Date(e.at).toLocaleString()}` : ''}</Text>
                </View>
              ))}
            </View>
          )}
        </View>
      )}
      {editable && (
        <TouchableOpacity style={s.adjustBtn} onPress={() => setEditing(true)} accessibilityRole="button" testID={`adjust-score-open-${matchup._id}`}>
          <Text style={s.adjustText}>Adjust score</Text>
        </TouchableOpacity>
      )}
      {editable && editing && (
        <AdjustModal matchup={matchup} league={league} home={home} away={away}
          onClose={() => setEditing(false)} onChanged={() => { setEditing(false); onChanged?.(); }} />
      )}
    </View>
  );
}

function AdjustModal({ matchup, league, home, away, onClose, onChanged }) {
  const isCategories = isCategoryMatchup(league, matchup);
  const [form, setForm] = useState(() => startingForm(matchup));
  const [busy, setBusy] = useState(false);
  const set = (patch) => setForm((f) => ({ ...f, ...patch }));
  const preview = previewScores(matchup, form.home, form.away);
  const awardOptions = [{ value: '', label: 'By stats' }, { value: 'home', label: home }, { value: 'away', label: away }, { value: 'tie', label: 'Tie' }];

  const submit = async () => {
    setBusy(true);
    try {
      const { data } = await api.post(`/matchups/${matchup._id}/score-adjustment`, buildAdjustment(form, isCategories));
      Alert.alert('Score adjusted', data?.result_changed ? 'The result changed and both owners were notified.' : 'The adjustment was applied.');
      onChanged();
    } catch (e) {
      Alert.alert('Could not adjust the score', errorMessage(e));
    } finally { setBusy(false); }
  };

  return (
    <Modal animationType="slide" transparent visible onRequestClose={onClose}>
      <View style={s.backdrop}>
        <View style={s.sheet} testID="score-adjustment-modal">
          <Text style={s.sheetTitle}>Adjust score — {home} vs {away}</Text>
          <Text style={s.body}>Every member can see this adjustment and your reason. It replaces any earlier adjustment and is kept through later NHL corrections.</Text>
          <ScrollView style={{ maxHeight: 340 }} keyboardShouldPersistTaps="handled">
            {!isCategories ? (
              <View>
                {[[home, 'home', matchup.home_score], [away, 'away', matchup.away_score]].map(([name, side, score]) => (
                  <View key={side} style={s.field}>
                    <Text style={s.label}>{name} (now {score})</Text>
                    <TextInput style={s.input} keyboardType="numbers-and-punctuation" value={form[side]} testID={`adjust-${side}-points`}
                      onChangeText={(v) => set({ [side]: v })} />
                  </View>
                ))}
                <Text style={s.body} testID="adjust-preview">After: {preview.home} – {preview.away} · {resultFor(preview.home, preview.away, home, away)}</Text>
              </View>
            ) : (
              (matchup.category_results || []).map((r) => (
                <View key={r.category} style={s.catRow}>
                  <Text style={s.label}>{categoryLabel(r.category)} <Text style={s.meta}>({r.home} – {r.away})</Text></Text>
                  <View style={s.pair}>
                    {['home', 'away'].map((side) => (
                      <TextInput key={side} style={[s.input, s.pairInput]} keyboardType="numbers-and-punctuation" placeholder={`${side === 'home' ? home : away} ±`}
                        placeholderTextColor="#71717A" value={String(form.stats[side][r.category] ?? '')} testID={`adjust-${side}-${r.category}`}
                        onChangeText={(v) => set({ stats: { ...form.stats, [side]: { ...form.stats[side], [r.category]: v } } })} />
                    ))}
                  </View>
                  <Chips options={awardOptions} value={form.winners[r.category] || ''} testID={`award-${r.category}`}
                    onChange={(v) => set({ winners: { ...form.winners, [r.category]: v } })} />
                </View>
              ))
            )}
          </ScrollView>
          <TextInput style={[s.input, s.reasonInput]} multiline maxLength={300} value={form.reason} onChangeText={(v) => set({ reason: v })}
            placeholder="Reason (shown to the league)" placeholderTextColor="#71717A" testID="adjust-reason" />
          <View style={s.actions}>
            <TouchableOpacity onPress={onClose} disabled={busy}><Text style={s.cancel}>Cancel</Text></TouchableOpacity>
            <TouchableOpacity style={[s.apply, !canSubmit(form) && s.applyOff]} disabled={!canSubmit(form) || busy} onPress={submit} testID="adjust-submit">
              {busy ? <ActivityIndicator color="#0A0A0A" /> : <Text style={s.applyText}>Apply adjustment</Text>}
            </TouchableOpacity>
          </View>
        </View>
      </View>
    </Modal>
  );
}

const s = StyleSheet.create({
  strip: { marginHorizontal: 12, marginBottom: 8, padding: 10, borderRadius: 8, borderWidth: 1 },
  strip_commissioner: { borderColor: 'rgba(251,191,36,0.4)', backgroundColor: 'rgba(251,191,36,0.1)' },
  strip_nhl: { borderColor: 'rgba(56,189,248,0.35)', backgroundColor: 'rgba(56,189,248,0.1)' },
  headline: { fontSize: 12, fontWeight: '700' },
  headline_commissioner: { color: '#FDE68A' },
  headline_nhl: { color: '#BAE6FD' },
  details: { marginTop: 8, gap: 6 },
  entry: { padding: 8, borderRadius: 6, backgroundColor: 'rgba(0,0,0,0.3)', gap: 2 },
  reason: { color: '#fff', fontSize: 12, fontWeight: '700' },
  body: { color: '#D4D4D8', fontSize: 11, lineHeight: 16 },
  meta: { color: '#71717A', fontSize: 10 },
  adjustBtn: { alignSelf: 'flex-start', marginHorizontal: 12, marginBottom: 10, paddingHorizontal: 12, paddingVertical: 7, borderRadius: 6, borderWidth: 1, borderColor: 'rgba(255,255,255,0.2)' },
  adjustText: { color: '#E4E4E7', fontSize: 12, fontWeight: '700' },
  backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.7)', justifyContent: 'flex-end' },
  sheet: { backgroundColor: '#141414', padding: 16, borderTopLeftRadius: 16, borderTopRightRadius: 16, gap: 10 },
  sheetTitle: { color: '#fff', fontSize: 16, fontWeight: '800' },
  field: { marginBottom: 8 },
  label: { color: '#E4E4E7', fontSize: 12, fontWeight: '600', marginBottom: 4 },
  input: { backgroundColor: '#0A0A0A', borderWidth: 1, borderColor: 'rgba(255,255,255,0.12)', borderRadius: 8, color: '#fff', paddingHorizontal: 10, paddingVertical: 8, fontSize: 14 },
  catRow: { marginBottom: 12, gap: 6 },
  pair: { flexDirection: 'row', gap: 8 },
  pairInput: { flex: 1 },
  reasonInput: { minHeight: 64, textAlignVertical: 'top' },
  actions: { flexDirection: 'row', justifyContent: 'flex-end', alignItems: 'center', gap: 16 },
  cancel: { color: '#A1A1AA', fontSize: 14, fontWeight: '600' },
  apply: { backgroundColor: '#00D2FF', paddingHorizontal: 16, paddingVertical: 10, borderRadius: 8 },
  applyOff: { opacity: 0.4 },
  applyText: { color: '#0A0A0A', fontWeight: '800', fontSize: 14 },
});
