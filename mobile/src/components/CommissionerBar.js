import React from 'react';
import { View, Text, Switch, StyleSheet } from 'react-native';

// The commissioner-mode switch (shown only to the league's commissioners) and, while it is on, the banner saying so.
export default function CommissionerBar({ on, onChange, teamName, viewingOther }) {
  return (
    <View testID="commissioner-bar">
      <View style={[s.row, on && s.rowOn]}>
        <Text style={s.shield}>🛡️</Text>
        <Text style={[s.label, on && s.labelOn]}>Commissioner mode</Text>
        <Switch testID="commissioner-mode-switch" value={on} onValueChange={onChange} trackColor={{ true: '#FBBF24' }} />
      </View>
      {on ? (
        <Text style={s.banner} testID="commissioner-banner">
          {viewingOther ? `Editing ${teamName}. ` : 'Editing your team. '}
          Moves, drops and adds are logged and the owner is told. The trade block stays with the team's owner.
        </Text>
      ) : null}
    </View>
  );
}

const s = StyleSheet.create({
  row: { flexDirection: 'row', alignItems: 'center', marginHorizontal: 10, marginTop: 8, paddingHorizontal: 12, paddingVertical: 8, borderRadius: 10, borderWidth: 1, borderColor: 'rgba(255,255,255,0.12)', backgroundColor: 'rgba(255,255,255,0.03)' },
  rowOn: { borderColor: 'rgba(251,191,36,0.7)', backgroundColor: 'rgba(251,191,36,0.1)' },
  shield: { fontSize: 16, marginRight: 8 },
  label: { flex: 1, color: '#A1A1AA', fontSize: 13, fontWeight: '700' },
  labelOn: { color: '#FBBF24' },
  banner: { color: '#FBBF24', fontSize: 11, marginHorizontal: 14, marginTop: 6 },
});
