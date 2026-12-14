# {{name}}

A small browser game: Vite, TypeScript and Vitest, no UI framework. Portrait screen, 390x844.

- `src/data.ts`: every number and label of the game. Balance changes happen here, not in the logic.
- `src/game.ts`: the rules, as pure functions with no DOM. Test them in `tests/`.
- `src/main.ts`: drawing and input only.
- The "CEO Debug" button shows the current state. Keep it working.
- `tests/game.test.ts` plays 200 random actions and checks that the state stays valid. Add every new action to the list in `src/data.ts`, so the test plays it.
- `npm run dev` runs the game, `npm test` the tests, `npx tsc --noEmit` the type check.
- Work reaches `development` through pull requests, never by a direct commit or push. `main` belongs to the owner.
