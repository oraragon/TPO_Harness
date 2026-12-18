# {{name}}

A small browser game: Vite, TypeScript and Vitest, no UI framework. Portrait screen, 390x844. The scaffold is empty on purpose: no demo, no buttons. The first issue builds the base screen from the design.

- `src/data.ts`: every number and label of the game. Balance changes happen here, not in the logic.
- `src/game.ts`: the rules, as pure functions with no DOM. Test them in `tests/`.
- `src/main.ts`: drawing and input only.
- When the game gets actions, add a test that plays a few hundred random actions with a seeded generator and checks that the state stays valid.
- Add a library only when the design needs it, pinned to an exact version in `package.json`, with `package-lock.json` updated.
- `npm run dev` runs the game, `npm test` the tests, `npx tsc --noEmit` the type check.
- Work reaches `development` through pull requests, never by a direct commit or push. `main` belongs to the owner.
