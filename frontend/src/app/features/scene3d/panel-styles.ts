/** How everything looks that opens beside the scene. */
export const PANEL_STYLES = `
  .panel { pointer-events: auto; min-height: 60px; overflow: auto; padding: 10px 12px; background: #fff; border: 1px solid #e3e6ea;
    border-radius: 10px; box-shadow: 0 6px 20px rgba(20, 30, 40, .14); font-size: 12.5px; color: #1f2a37; display: flex;
    flex-direction: column; gap: 7px; }
  .panel > * { flex: none; }
  header { display: flex; justify-content: space-between; gap: 8px; }
  header div { min-width: 0; }
  header small { display: block; color: #6b7480; font-size: 11px; }
  header strong { display: block; overflow-wrap: anywhere; }
  h3 { margin: 0; font-size: 14px; }
  .close { border: 0; background: none; font-size: 18px; line-height: 1; cursor: pointer; color: #6b7480; align-self: flex-start; }
  .segmented { display: flex; border: 1px solid #e3e6ea; border-radius: 7px; overflow: hidden; }
  .segmented button { flex: 1; min-width: 0; border: 0; background: none; padding: 5px 6px; font: inherit; font-size: 12px; cursor: pointer;
    color: #4a5361; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .segmented button.on { background: #eef6f1; color: var(--brand); font-weight: 600; }
  p { margin: 0; color: #4a5361; }
  summary { cursor: pointer; line-height: 1.35; }
  summary b { color: #6b7480; font-weight: 600; white-space: nowrap; }
  .indent { font-size: 11.5px; margin: 3px 0 3px 14px; overflow-wrap: anywhere; }
  .element, .next { display: block; width: 100%; text-align: left; border: 0; background: none; padding: 3px 0 3px 14px; font: inherit; cursor: pointer; }
  .element { color: #1c5fa8; overflow: hidden; text-overflow: ellipsis; }
  .element:hover { background: #f3f5f7; }
  .next, .plain { color: var(--brand); font-weight: 600; }
  .plain, .main { border: 0; background: none; padding: 0; font: inherit; font-weight: 600; cursor: pointer; align-self: flex-start; }
  .main { padding: 6px 12px; border-radius: 7px; background: var(--brand); color: #fff; }
  .main:disabled { opacity: .5; cursor: default; }
  input[type=text] { width: 100%; min-width: 0; padding: 5px 7px; border: 1px solid #d5dadf; border-radius: 6px; font: inherit; }
  input[type=file] { width: 100%; font: inherit; }
`;
