import React from 'react';
import { Text, TouchableOpacity, StyleSheet } from 'react-native';

// The trade block bullhorn: lit amber when the asset is listed, dim when it is not. Tap to toggle.
export default function BullhornButton({ active, onPress, disabled, busy, label, testID }) {
  return (
    <TouchableOpacity
      testID={testID}
      accessibilityRole="button"
      accessibilityLabel={`${active ? 'Remove from' : 'Add to'} trade block${label ? `: ${label}` : ''}`}
      accessibilityState={{ selected: !!active, disabled: !!disabled || !!busy }}
      disabled={disabled || busy}
      onPress={onPress}
      hitSlop={{ top: 8, bottom: 8, left: 8, right: 8 }}
      style={[s.btn, active && s.on, (disabled || busy) && s.dim]}
    >
      <Text style={[s.icon, !active && s.iconOff]}>📣</Text>
    </TouchableOpacity>
  );
}

const s = StyleSheet.create({
  btn: { width: 34, height: 34, borderRadius: 8, alignItems: 'center', justifyContent: 'center', borderWidth: 1, borderColor: 'rgba(255,255,255,0.12)', marginRight: 10 },
  on: { borderColor: 'rgba(251,191,36,0.7)', backgroundColor: 'rgba(251,191,36,0.18)' },
  dim: { opacity: 0.45 },
  icon: { fontSize: 16 },
  iconOff: { opacity: 0.45 },
});
