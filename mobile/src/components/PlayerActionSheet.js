import React from 'react';
import { Modal, View, Text, TouchableOpacity, StyleSheet } from 'react-native';
import { sectionLabel } from '../lib/commissioner';

// Commissioner actions for one player: move to another part of the lineup, or drop.
export default function PlayerActionSheet({ player, targets, busy, onMove, onDrop, onClose }) {
  return (
    <Modal visible={!!player} transparent animationType="slide" onRequestClose={onClose}>
      <View style={s.backdrop}>
        <View style={s.sheet} testID="player-action-sheet">
          {player ? (
            <>
              <Text style={s.title}>{player.name}</Text>
              <Text style={s.sub}>{player.position} · now in {sectionLabel(player.roster_section)}</Text>
              <Text style={s.group}>MOVE TO</Text>
              {targets.length === 0 ? <Text style={s.sub}>No other place to move this player.</Text> : targets.map((t) => (
                <TouchableOpacity key={t.key} testID={`move-${t.key}`} style={[s.btn, busy && s.dim]} disabled={busy} onPress={() => onMove(t)}>
                  <Text style={s.btnText}>{t.label}</Text>
                </TouchableOpacity>
              ))}
              <TouchableOpacity testID="drop-player" style={[s.btn, s.danger, busy && s.dim]} disabled={busy} onPress={onDrop}>
                <Text style={[s.btnText, s.dangerText]}>Drop {player.name}</Text>
              </TouchableOpacity>
            </>
          ) : null}
          <TouchableOpacity testID="action-sheet-close" style={s.close} onPress={onClose}><Text style={s.closeText}>Close</Text></TouchableOpacity>
        </View>
      </View>
    </Modal>
  );
}

const s = StyleSheet.create({
  backdrop: { flex: 1, backgroundColor: 'rgba(0,0,0,0.6)', justifyContent: 'flex-end' },
  sheet: { backgroundColor: '#141414', padding: 18, borderTopLeftRadius: 16, borderTopRightRadius: 16, borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)' },
  title: { color: '#fff', fontSize: 18, fontWeight: '800' },
  sub: { color: '#A1A1AA', fontSize: 12, marginTop: 2, marginBottom: 6 },
  group: { color: '#A1A1AA', fontSize: 10, letterSpacing: 1, marginTop: 10, marginBottom: 6 },
  btn: { paddingVertical: 12, paddingHorizontal: 14, borderRadius: 10, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', marginBottom: 8 },
  btnText: { color: '#fff', fontSize: 14, fontWeight: '600' },
  danger: { borderColor: 'rgba(239,68,68,0.6)', marginTop: 8 },
  dangerText: { color: '#F87171' },
  dim: { opacity: 0.5 },
  close: { alignItems: 'center', paddingVertical: 12 },
  closeText: { color: '#A1A1AA', fontWeight: '700' },
});
