// Generates the OpenUI system prompt and spec for the backend from the shared component schemas.
// Run after changing src/app/features/genui/schema.ts:  npm run genui:prompt
import { writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { createLibrary, defineComponent, generateSystemPrompt } from '@openuidev/lang-core';

import { PROMPT_OPTIONS, SCHEMAS } from '../src/app/features/genui/schema.ts';

const here = dirname(fileURLToPath(import.meta.url));
const out = resolve(here, '../../backend/src/gridwright/agents/genui');

const library = createLibrary({
  root: 'Stack',
  components: Object.entries(SCHEMAS).map(([name, s]) =>
    defineComponent({ name, description: s.description, props: s.props, component: null }),
  ),
});
const spec = library.toSpec();
const prompt = generateSystemPrompt({ library: spec, promptOptions: PROMPT_OPTIONS });

writeFileSync(resolve(out, 'system_prompt.txt'), prompt + '\n');
writeFileSync(resolve(out, 'spec.json'), JSON.stringify({ root: spec.root, components: spec.components }, null, 2) + '\n');
console.log(`wrote ${out}/system_prompt.txt (${prompt.length} chars) and spec.json`);
