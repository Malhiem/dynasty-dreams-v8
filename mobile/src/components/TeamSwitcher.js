import React from 'react';
import { ScrollView, Text, TouchableOpacity, StyleSheet } from 'react-native';

// Chip row to look at any team's roster in the league (yours first). Hidden when there is only one team.
export default function TeamSwitcher({ teams, activeId, myTeamId, onSelect }) {
  if (!teams || teams.length < 2) return null;
  const ordered = [...teams].sort((a, b) => Number(b.id === myTeamId) - Number(a.id === myTeamId));
  return (
    <ScrollView horizontal showsHorizontalScrollIndicator={false} style={s.bar} contentContainerStyle={s.inner} testID="team-switcher">
      {ordered.map((t) => {
        const active = t.id === activeId;
        return (
          <TouchableOpacity key={t.id} testID={`team-chip-${t.id}`} onPress={() => onSelect(t.id)} style={[s.chip, active && s.chipOn]}>
            <Text style={[s.text, active && s.textOn]} numberOfLines={1}>{t.id === myTeamId ? `${t.name} (you)` : t.name}</Text>
          </TouchableOpacity>
        );
      })}
    </ScrollView>
  );
}

const s = StyleSheet.create({
  bar: { flexGrow: 0, borderBottomWidth: 1, borderBottomColor: 'rgba(255,255,255,0.08)' },
  inner: { paddingHorizontal: 10, paddingVertical: 8, gap: 8 },
  chip: { paddingHorizontal: 14, paddingVertical: 6, borderRadius: 16, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', maxWidth: 200 },
  chipOn: { borderColor: '#FBBF24', backgroundColor: 'rgba(251,191,36,0.12)' },
  text: { color: '#A1A1AA', fontSize: 12, fontWeight: '600' },
  textOn: { color: '#FBBF24' },
});
