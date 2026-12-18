import React, { useEffect, useState } from 'react';
import { Modal, View, Text, TextInput, FlatList, TouchableOpacity, StyleSheet } from 'react-native';
import api from '../lib/api';
import { errorMessage } from '../lib/errors';

// Commissioner: find an unrostered player to add to the team being edited.
export default function FreeAgentPicker({ visible, leagueId, teamName, busy, onPick, onClose }) {
  const [search, setSearch] = useState('');
  const [players, setPlayers] = useState([]);
  const [error, setError] = useState(null);

  useEffect(() => {
    if (!visible || !leagueId) return undefined;
    let stale = false;
    const t = setTimeout(async () => {
      try {
        const params = new URLSearchParams({ league_id: leagueId, availability: 'free_agent', limit: '25', page: '1' });
        if (search.trim()) params.append('search', search.trim());
        const { data } = await api.get(`/players?${params}`);
        if (!stale) { setPlayers(data.players || []); setError(null); }
      } catch (e) { if (!stale) setError(errorMessage(e, 'Could not load free agents.')); }
    }, 300);
    return () => { stale = true; clearTimeout(t); };
  }, [visible, leagueId, search]);

  return (
    <Modal visible={visible} animationType="slide" onRequestClose={onClose}>
      <View style={s.container} testID="free-agent-picker">
        <Text style={s.title}>Add a free agent to {teamName}</Text>
        <TextInput testID="free-agent-search" style={s.input} placeholder="Search free agents..." placeholderTextColor="#52525B" value={search} onChangeText={setSearch} autoCorrect={false} />
        {error ? <Text style={s.error}>{error}</Text> : null}
        <FlatList
          data={players}
          keyExtractor={(p) => String(p._id)}
          ListEmptyComponent={<Text style={s.empty}>{error ? '' : 'No free agents found'}</Text>}
          renderItem={({ item }) => (
            <TouchableOpacity testID={`free-agent-${item._id}`} style={[s.row, busy && s.dim]} disabled={busy} onPress={() => onPick(item)}>
              <View style={s.pos}><Text style={s.posText}>{item.position}</Text></View>
              <View style={s.info}><Text style={s.name}>{item.name}</Text><Text style={s.meta}>{item.team} · {item.games_played || 0}GP</Text></View>
              <Text style={s.add}>Add</Text>
            </TouchableOpacity>
          )}
        />
        <TouchableOpacity testID="free-agent-close" style={s.close} onPress={onClose}><Text style={s.closeText}>Done</Text></TouchableOpacity>
      </View>
    </Modal>
  );
}

const s = StyleSheet.create({
  container: { flex: 1, backgroundColor: '#0A0A0A', padding: 16, paddingTop: 48 },
  title: { color: '#fff', fontSize: 18, fontWeight: '800', marginBottom: 12 },
  input: { backgroundColor: '#141414', color: '#fff', borderRadius: 8, paddingHorizontal: 12, paddingVertical: 10, borderWidth: 1, borderColor: 'rgba(255,255,255,0.12)', marginBottom: 8 },
  error: { color: '#F87171', fontSize: 12, marginBottom: 6 },
  empty: { color: '#A1A1AA', textAlign: 'center', marginTop: 40 },
  row: { flexDirection: 'row', alignItems: 'center', paddingVertical: 10, borderBottomWidth: 1, borderBottomColor: 'rgba(255,255,255,0.05)' },
  pos: { width: 36, height: 36, borderRadius: 8, backgroundColor: '#00D2FF20', alignItems: 'center', justifyContent: 'center' },
  posText: { color: '#00D2FF', fontSize: 12, fontWeight: '700' },
  info: { flex: 1, marginLeft: 12 },
  name: { color: '#fff', fontSize: 14, fontWeight: '600' },
  meta: { color: '#A1A1AA', fontSize: 11, marginTop: 2 },
  add: { color: '#FBBF24', fontWeight: '800' },
  dim: { opacity: 0.5 },
  close: { alignItems: 'center', paddingVertical: 14 },
  closeText: { color: '#A1A1AA', fontWeight: '700' },
});
