import React from 'react';
import { View, Text, TouchableOpacity, StyleSheet } from 'react-native';

// A wrapped row of single-choice chips. options: [{value, label}]
export default function Chips({ options, value, onChange, testID }) {
  return (
    <View style={s.wrap} testID={testID}>
      {options.map((o) => {
        const active = o.value === value;
        return (
          <TouchableOpacity
            key={String(o.value)}
            testID={testID ? `${testID}-${o.value}` : undefined}
            accessibilityRole="button"
            accessibilityState={{ selected: active }}
            style={[s.chip, active && s.on]}
            onPress={() => onChange(o.value)}
          >
            <Text style={[s.text, active && s.textOn]}>{o.label}</Text>
          </TouchableOpacity>
        );
      })}
    </View>
  );
}

const s = StyleSheet.create({
  wrap: { flexDirection: 'row', flexWrap: 'wrap', gap: 6 },
  chip: { paddingHorizontal: 10, paddingVertical: 7, borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', backgroundColor: '#141414' },
  on: { borderColor: '#00D2FF', backgroundColor: 'rgba(0,210,255,0.12)' },
  text: { color: '#A1A1AA', fontSize: 12, fontWeight: '600' },
  textOn: { color: '#00D2FF' },
});
