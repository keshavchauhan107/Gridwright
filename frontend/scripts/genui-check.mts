// Parses OpenUI Lang programs against the chat component library and reports errors.
// Usage: node --no-warnings scripts/genui-check.mts programs.json   (a JSON object or array of programs)
import { readFileSync } from 'node:fs';

import { createLibrary, createParser, defineComponent } from '@openuidev/lang-core';

import { SCHEMAS } from '../src/app/features/genui/schema.ts';

const library = createLibrary({
  root: 'Stack',
  components: Object.entries(SCHEMAS).map(([name, s]) =>
    defineComponent({ name, description: s.description, props: s.props, component: null }),
  ),
});
const parser = createParser(library.toJSONSchema());
const input = JSON.parse(readFileSync(process.argv[2], 'utf8'));
let failed = 0;
for (const [key, program] of Object.entries<string>(input)) {
  const result = parser.parse(program);
  const problems = [...result.meta.errors, ...result.meta.unresolved.map((u: string) => `unresolved ${u}`)];
  const ok = result.root && !problems.length && !result.meta.orphaned?.length;
  if (!ok) failed++;
  console.log(`${ok ? 'ok  ' : 'FAIL'} ${key}${ok ? '' : ' ' + JSON.stringify({ problems, orphaned: result.meta.orphaned, root: !!result.root })}`);
}
process.exit(failed ? 1 : 0);
