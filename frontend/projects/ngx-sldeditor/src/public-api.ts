/*
 * Public API Surface of ngx-sldeditor.
 *
 * Mirrors the React original's `src/index.ts` export for export, with the
 * React components replaced by Angular ones:
 *
 *   <OneLineEditor>  → <sld-editor>   (SldEditorComponent)
 *   <OneLineViewer>  → <sld-viewer>   (SldViewerComponent)
 *   <FileMenu>       → <sld-file-menu>
 *   <ExportMenu>     → <sld-export-menu>
 *
 * The zustand stores (`useEditorStore`, `useLocale`, `useHostActions`,
 * `useOnboarding`) are the same objects as in the original, created with
 * `zustand/vanilla`: `getState()`, `setState()`, `subscribe()` work as
 * documented upstream. In Angular, read them reactively with `fromStore()`.
 */

// ----------------------------------------------------------- Angular surface
export { SldEditorComponent } from './lib/ui/editor/sld-editor.component';
export type { SldEditorApi } from './lib/ui/editor/sld-editor.component';
export { SldViewerComponent } from './lib/ui/viewer/sld-viewer.component';
export type { SldViewerApi, SldElementClick } from './lib/ui/viewer/sld-viewer.component';
export { SldFileMenu } from './lib/ui/chrome/file-menu';
export { SldExportMenu } from './lib/ui/chrome/export-menu';
export { SldIconComponent, SldIconDirective } from './lib/ui/shared/icon.component';
export type { SldIcon } from './lib/ui/shared/icon.component';
export {
  provideSldEditor,
  SLD_EDITOR_CONFIG,
  DEFAULT_CONFIG,
  DEFAULT_FEATURES,
  ALL_TOOLS,
  mergeConfig,
} from './lib/ui/config';
export type { SldEditorConfig, SldEditorConfigInput, SldEditorFeatures } from './lib/ui/config';
export { SldEditorContext } from './lib/ui/editor/editor-context';
export { SldInspectorSection } from './lib/ui/editor/inspector-section.directive';
export type { SldInspectorSectionContext } from './lib/ui/editor/inspector-section.directive';
export { SldUnderlayLayer } from './lib/ui/canvas/layers/underlay-layer';
export {
  fromStore,
  select,
  injectEditorStore,
  injectRuntime,
  shallowEqual,
  SLD_EDITOR_STORE,
  SLD_RUNTIME,
} from './lib/ui/store/store-signal';
export { SldI18n } from './lib/ui/i18n/i18n.service';

// --------------------------------------------- runtime viewer / data binding
export { createStaticTagSource, toTagValue } from './lib/core/runtime/tag-source';
export type { TagSource, StaticTagSource } from './lib/core/runtime/tag-source';
export {
  resolveBindings,
  bindingsOf,
  upsertBinding,
  removeBindings,
} from './lib/core/runtime/bindings';
export type { ResolvedElementProps } from './lib/core/runtime/bindings';

// --------------------------------------------------------- data-model types
export type {
  AlarmLevel,
  Annotation,
  AnnotationFill,
  AnnotationId,
  AnnotationKind,
  AnnotationPatch,
  AnnotationStroke,
  AnnotationStrokeWidth,
  BindableProp,
  Binding,
  BoxAnnotation,
  Bus,
  BusId,
  BusLayout,
  DiagramColor,
  DiagramFile,
  DiagramMeta,
  GridplanMeta,
  Underlay,
  EquipmentRef,
  DiagramType,
  DiagramVersion,
  Element,
  ElementId,
  EllipseAnnotation,
  Junction,
  JunctionId,
  JunctionLayout,
  LibraryEntry,
  LibraryLabelAnchor,
  LibraryParamField,
  LibrarySource,
  LibraryStateField,
  LibraryStretchable,
  LibraryTerminal,
  LineAnnotation,
  LineArrow,
  Mapping,
  NodeId,
  Orientation,
  ParamValue,
  PinName,
  Placement,
  RectAnnotation,
  TableAnnotation,
  Tag,
  TagPrimitive,
  TagQuality,
  TagType,
  TagValue,
  TextAnnotation,
  TerminalRef,
  Wire,
  WireEnd,
  WireId,
} from './lib/core/model';

export { annotationKind, isTextAnnotation } from './lib/core/model';

// ------------------------------------------------------------ drawing sheets
export type {
  Sheet,
  PaperId,
  SheetOrientation,
  TitleBlockShared,
  SheetOwnField,
  SheetSharedField,
  SheetPrimitives,
  SheetFieldLabels,
} from './lib/core/model';
export {
  PAPER_MM,
  PAPER_ORDER,
  PAPER_LABEL,
  UNITS_PER_MM,
  MM_PER_UNIT,
  NICE_SCALES,
  SHEET_OWN_FIELDS,
  SHEET_SHARED_FIELDS,
  PRINT_TEXT_MIN_MM,
  PRINT_TEXT_TARGET_MM,
  PRINT_STROKE_MIN_MM,
  clampSheetScale,
  paperMm,
  sheetRect,
  sheetContentArea,
  formatSheetScale,
  printedMm,
  labelFontForPrint,
  fitScale,
  sheetAroundBox,
  sheetIndexAt,
  migrateLegacyFrame,
  sheetPrimitives,
  DIAGRAM_TYPES,
  diagramTypeOf,
  isCircuitDiagram,
  entryFitsDiagramType,
  pinLabelOf,
  numberWiresByPotential,
  isWireNumber,
} from './lib/core/model';

// ---------------------------------------------------------------- ink colours
export { COLOR_ORDER, NAMED_COLORS, dxfColor, exportInk, inkClass } from './lib/core/lib/colors';
export type { ColorSpec } from './lib/core/lib/colors';
export { useHostActions } from './lib/core/hooks/use-host-actions';
export type { HostActions, HealthEvent } from './lib/core/hooks/use-host-actions';
export { useOnboarding } from './lib/core/hooks/use-onboarding';

// ------------------------------------------------- circuit-diagram conductors
export {
  CONDUCTOR_PRESETS,
  RAIL_PRESETS,
  applyConductor,
  applyRailPreset,
  longestWire,
  nodeHasConductor,
  railHasPreset,
  wireHasConductor,
} from './lib/core/lib/conductors';
export type { ConductorPreset, RailPreset } from './lib/core/lib/conductors';

// ------------------------------------------------ document-defined symbols
export {
  ALLOWED_ELEMENTS,
  ALLOWED_ATTRS,
  sanitizeSymbolSvg,
  validateCustomKind,
} from './lib/core/lib/custom-kind';
export type { SanitizeResult, KindProblem } from './lib/core/lib/custom-kind';

// ----------------------------------------------------------- compiler / model
export {
  compile,
  LIBRARY,
  getLibraryEntry,
  mergeCustomKinds,
  isCustomKind,
  CUSTOM_KIND_PREFIX,
  emptyInternalModel,
  resolvePlacement,
  transformPoint,
  transformOrientation,
  orientationVec,
} from './lib/core/compiler';
export type {
  BusGeometry,
  ConnectivityNode,
  Diagnostic,
  InternalModel,
  ResolvedBus,
  ResolvedElement,
  ResolvedJunction,
  ResolvedPlacement,
  TerminalGeometry,
  WireRender,
} from './lib/core/compiler';

// --------------------------------------------------------------------- store
export {
  useEditorStore,
  createEditorStore,
  soleSelectedAnnotation,
  configureEditorPersistence,
  rehydrateEditorStore,
} from './lib/core/store';
export type {
  EditorState,
  EditorStoreApi,
  EditorPersistenceOptions,
  ToolId,
} from './lib/core/store';

// ------------------------------------------------------------- id allocation
export {
  circuitTagCode,
  newAnnotationId,
  newBusId,
  newCircuitTag,
  newElementId,
  newJunctionId,
  newPlacedElement,
  wireIdFromEnds,
} from './lib/core/store/id-allocator';

// ---------------------------------------------------------------------- i18n
export { useLocale, translate } from './lib/core/i18n';
export type { Locale } from './lib/core/i18n';

// --------------------------------------------------------------------- theme
export { applyTheme, getInitialTheme, setThemeTarget } from './lib/core/hooks/use-theme';
export type { Theme } from './lib/core/hooks/use-theme';

// ----------------------------------------------------------- viewport helpers
export { fitToContent, fitToContentSoon, fitToWorldRect } from './lib/core/canvas/fit-to-content';
export { getViewportApi } from './lib/core/canvas/viewport-bus';
export type { Viewport, ViewportApi } from './lib/core/canvas/viewport';
export { sheetFieldLabels, sheetOfText } from './lib/core/i18n/sheet-labels';

// ---------------------------------------------------------------- exporters
export { buildExportSvg, downloadSvg, downloadPng, exportPng } from './lib/core/lib/export-image';
export { PNG_DIAGRAM_KEYWORD, embedDiagramInPng, readDiagramFromPng } from './lib/core/lib/png-embed';
export { buildExportDxf, downloadDxf } from './lib/core/lib/export-dxf';
export type { DxfExportOptions } from './lib/core/lib/export-dxf';
export { saveDiagram, openDiagram } from './lib/core/lib/file-io';
export type { FileSession } from './lib/core/lib/file-io';

// -------------------------------------------------------------- health check
export { checkHealth, parseRatio, sameVoltageLevel } from './lib/core/health';
export type {
  HealthCode,
  HealthIssue,
  HealthReport,
  HealthSeverity,
  LoadSummary,
} from './lib/core/health';
export { sheetExportRegion, sheetMinStroke, sheetExportOptions } from './lib/core/lib/export-sheets';

// Building blocks for hosts (ngx-sldeditor additions): the panels to dock in a host side panel, and the toolbar
// button / upward menu to build host toolbars that look like the editor's.
export { SldRightPanel } from './lib/ui/panels/right-panel';
export { SldLibraryPopover } from './lib/ui/panels/library-popover';
export { SldToolbarButton, popoverItemClass } from './lib/ui/chrome/floating-toolbar';
export { SldUpwardPopover } from './lib/ui/shared/upward-popover';
