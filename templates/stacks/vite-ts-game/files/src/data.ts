export const data = {
  title: '{{name}}',
  startEnergy: 10,
  maxEnergy: 10,
  restEnergy: 3,
  startPower: 1,
  upgradeCost: 20,
  actions: ['tap', 'rest', 'upgrade'],
  labels: { tap: 'Tap', rest: 'Rest', upgrade: 'Upgrade', debug: 'CEO Debug' },
} as const;
