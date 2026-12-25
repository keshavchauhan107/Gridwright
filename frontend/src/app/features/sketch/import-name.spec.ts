import { importName } from './sketch-upload.component';

describe('importName', () => {
  it('names an import without a feeder name by its local date and time', () => {
    expect(importName(new Date(2026, 10, 13, 9, 5))).toBe('SLD 13 Nov 2026 09:05');
  });
});
