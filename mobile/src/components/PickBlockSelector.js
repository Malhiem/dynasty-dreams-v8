import React, { useState } from 'react';
import { View, Text, TouchableOpacity, StyleSheet } from 'react-native';
import BullhornButton from './BullhornButton';
import { pickName } from '../lib/tradeBlock';

// Draft picks for the trade block: choose one pick from the dropdown, then toggle its bullhorn.
// `picks` are rows from pickRows(); `listed` is a Set of pick ids already on the block.
export default function PickBlockSelector({ picks, listed, busy, onToggle, readOnly }) {
  const [open, setOpen] = useState(false);
  const [selectedId, setSelectedId] = useState(null);
  const selected = picks.find((p) => p.id === selectedId) || null;
  const isListed = (p) => listed.has(String(p.id));

  return (
    <View style={s.card} testID="pick-block-selector">
      <Text style={s.label}>{readOnly ? 'DRAFT PICKS · TRADE BLOCK (VIEW ONLY)' : 'DRAFT PICKS · TRADE BLOCK'}</Text>
      {picks.length === 0 ? (
        <Text style={s.empty}>{readOnly ? 'This team holds no draft picks.' : 'You hold no draft picks.'}</Text>
      ) : (
        <>
          <View style={s.row}>
            <TouchableOpacity testID="pick-dropdown" style={s.dropdown} onPress={() => setOpen((o) => !o)} accessibilityRole="button" accessibilityLabel="Choose a draft pick">
              <Text style={[s.dropText, !selected && s.placeholder]} numberOfLines={1}>
                {selected ? `${isListed(selected) ? '📣 ' : ''}${pickName(selected)}` : 'Select a pick'}
              </Text>
              <Text style={s.caret}>{open ? '▴' : '▾'}</Text>
            </TouchableOpacity>
            <BullhornButton
              testID="pick-bullhorn"
              active={!!selected && isListed(selected)}
              disabled={!selected || !!readOnly}
              busy={!!selected && busy === selected.id}
              label={selected ? pickName(selected) : undefined}
              onPress={() => selected && onToggle(selected)}
            />
          </View>
          {open ? (
            <View style={s.menu} testID="pick-menu">
              {picks.map((p) => (
                <TouchableOpacity
                  key={p.id}
                  testID={`pick-option-${p.id}`}
                  style={[s.option, p.id === selectedId && s.optionOn]}
                  onPress={() => { setSelectedId(p.id); setOpen(false); }}
                >
                  <Text style={s.optionText}>{isListed(p) ? '📣 ' : ''}{pickName(p)}</Text>
                </TouchableOpacity>
              ))}
            </View>
          ) : null}
          <Text style={s.hint}>
            {selected ? (isListed(selected) ? 'On the trade block. Tap the bullhorn to take it off.' : 'Tap the bullhorn to put this pick on the trade block.') : 'Pick one, then tap the bullhorn.'}
          </Text>
        </>
      )}
    </View>
  );
}

const s = StyleSheet.create({
  card: { marginHorizontal: 10, marginBottom: 10, padding: 12, backgroundColor: '#141414', borderRadius: 10, borderWidth: 1, borderColor: 'rgba(255,255,255,0.1)' },
  label: { color: '#A1A1AA', fontSize: 10, letterSpacing: 1, marginBottom: 8 },
  row: { flexDirection: 'row', alignItems: 'center' },
  dropdown: { flex: 1, flexDirection: 'row', alignItems: 'center', justifyContent: 'space-between', paddingHorizontal: 12, paddingVertical: 10, marginRight: 10, borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.15)', backgroundColor: 'rgba(255,255,255,0.03)' },
  dropText: { color: '#fff', fontSize: 13, flex: 1 },
  placeholder: { color: '#A1A1AA' },
  caret: { color: '#A1A1AA', marginLeft: 8 },
  menu: { marginTop: 8, borderRadius: 8, borderWidth: 1, borderColor: 'rgba(255,255,255,0.12)', overflow: 'hidden' },
  option: { paddingHorizontal: 12, paddingVertical: 10, borderBottomWidth: 1, borderBottomColor: 'rgba(255,255,255,0.05)' },
  optionOn: { backgroundColor: 'rgba(0,210,255,0.1)' },
  optionText: { color: '#fff', fontSize: 13 },
  hint: { color: '#A1A1AA', fontSize: 11, marginTop: 8 },
  empty: { color: '#A1A1AA', fontSize: 12 },
});
