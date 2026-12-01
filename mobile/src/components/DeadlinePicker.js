import React from 'react';
import { View, Text, TouchableOpacity, StyleSheet } from 'react-native';
import { DEADLINE_OPTIONS } from '../lib/tradeDeadline';

// "Respond within" — how long the other team has to answer. Same twelve options
// as the web trade maker.
export default function DeadlinePicker({ value, onChange }) {
  const current = value || 'indefinite';
  return (
    <View>
      <Text style={s.label}>Respond within</Text>
      <View style={s.grid} testID="deadline-picker">
        {DEADLINE_OPTIONS.map((o) => {
          const active = o.value === current;
          return (
            <TouchableOpacity
              key={o.value}
              testID={`deadline-${o.value}`}
              accessibilityRole="button"
              accessibilityState={{ selected: active }}
              style={[s.chip, active && s.chipActive]}
              onPress={() => onChange(o.value)}
            >
              <Text style={[s.chipText, active && s.chipTextActive]}>{o.label}</Text>
            </TouchableOpacity>
          );
        })}
      </View>
    </View>
  );
}

const s = StyleSheet.create({
  label: { color: '#A1A1AA', fontSize: 11, fontWeight: '700', letterSpacing: 1, textTransform: 'uppercase', marginBottom: 8 },
  grid: { flexDirection: 'row', flexWrap: 'wrap', gap: 8 },
  chip: { paddingHorizontal: 12, paddingVertical: 8, borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', backgroundColor: '#141414' },
  chipActive: { borderColor: '#00D2FF', backgroundColor: 'rgba(0,210,255,0.12)' },
  chipText: { color: '#A1A1AA', fontSize: 12, fontWeight: '600' },
  chipTextActive: { color: '#00D2FF' },
});
