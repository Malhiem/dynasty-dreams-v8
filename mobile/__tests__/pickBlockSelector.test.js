// The picks dropdown: choose a pick, then toggle its bullhorn. No renderer in this jest setup, so React's state hook is a
// plain re-render loop and the element tree is walked directly.
jest.mock('react-native', () => ({ View: 'View', Text: 'Text', TouchableOpacity: 'TouchableOpacity', StyleSheet: { create: (s) => s } }));
let mockSlots = [];
let mockCursor = 0;
jest.mock('react', () => ({
  ...jest.requireActual('react'),
  useState: (init) => {
    const i = mockCursor++;
    if (!(i in mockSlots)) mockSlots[i] = init;
    return [mockSlots[i], (v) => { mockSlots[i] = typeof v === 'function' ? v(mockSlots[i]) : v; }];
  },
}));

const PickBlockSelector = require('../src/components/PickBlockSelector').default;
const BullhornButton = require('../src/components/BullhornButton').default;

const picks = [{ id: 'k1', year: 2027, round: 1, from: null }, { id: 'k2', year: 2027, round: 2, from: 'Rival' }];
const render = (props) => { mockCursor = 0; return PickBlockSelector({ picks, listed: new Set(), busy: null, onToggle: jest.fn(), ...props }); };
const find = (node, testID) => {
  let hit = null;
  const walk = (n) => {
    if (!n || typeof n !== 'object' || hit) return;
    if (Array.isArray(n)) return n.forEach(walk);
    if (n.props?.testID === testID) { hit = n; return; }
    if (n.type === BullhornButton && n.props.testID === testID) { hit = n; return; }
    walk(n.props?.children);
  };
  walk(node);
  return hit;
};

beforeEach(() => { mockSlots = []; });

test('the bullhorn is off until a pick is chosen', () => {
  expect(find(render(), 'pick-bullhorn').props.disabled).toBe(true);
});

test('open the dropdown, choose a pick, then the bullhorn toggles that pick', () => {
  const onToggle = jest.fn();
  find(render({ onToggle }), 'pick-dropdown').props.onPress();                  // open
  find(render({ onToggle }), 'pick-option-k2').props.onPress();                 // choose the second pick
  const horn = find(render({ onToggle }), 'pick-bullhorn');
  expect(horn.props.disabled).toBe(false);
  expect(horn.props.label).toBe('2027 · Round 2 · from Rival');
  horn.props.onPress();
  expect(onToggle).toHaveBeenCalledWith(picks[1]);
});

test('a listed pick shows its bullhorn lit', () => {
  const listed = new Set(['k1']);
  find(render({ listed }), 'pick-dropdown').props.onPress();
  find(render({ listed }), 'pick-option-k1').props.onPress();
  expect(find(render({ listed }), 'pick-bullhorn').props.active).toBe(true);
});

test('with no picks the selector says so and offers no bullhorn', () => {
  expect(find(render({ picks: [] }), 'pick-bullhorn')).toBeNull();
});
