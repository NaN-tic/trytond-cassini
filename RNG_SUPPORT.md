# Tryton view schema coverage

This review compares Cassini with the Tryton 8.0 Relax NG schemas in
`trytond/ir/ui`, the field definitions in `trytond/model/fields` and the
Sao renderers in `sao/src/view`. The `list-form` view uses the form schema.

## Form

- Root: `on_write`, `creatable`, `col`, `cursor`, `scan_code`,
  `scan_code_depends` and `scan_code_states`.
- Structure: `label`, `field`, `image`, `separator`, `newline`, `button`,
  `link`, `notebook`/`page`, `group`, `hpaned` and `vpaned`.
- State and layout: `states`, `readonly`, `invisible`, `required`,
  `colspan`, `rowspan`, `xalign`, `yalign`, `xexpand`, `xfill`, `yexpand`,
  `yfill`, `width`, `height`, `help` and `help_field`.
- Field behaviour: `widget`, `factor`, `symbol`, `filename`,
  `filename_visible`, `completion`, `create`, `delete`, `view_ids`,
  `orientation`, `pre_validate`, `spell`, `mode`, `product` and `toolbar`.
- Images and links: field/value images, URL images, colour swatches, sizes,
  action links, URL size query parameters and state evaluation.
- Buttons: class and instance methods, states, confirmation, icon, keyword,
  change metadata, rule click counts and multiple selection.

Barcode scanning honours the declared dependencies and states. Loop mode
requests focus after submission. Nested `col`/`colspan` grids, row spans,
homogeneous groups, dimensions and alignment are translated to CSS grid.
Page titles support vertical orientation with `angle`. Expandable groups remain native keyboard-accessible
`details` elements. Relation-created records carry an origin descriptor and
are linked back to the unfinished many2one, one2one or x2many value after save.

## Tree

- Root: `on_write`, `editable`, `creatable`, `sequence`, `keyword_open`,
  `tree_state` and `visual`.
- Fields: all tree widget names, `readonly`, `tree_invisible`, `optional`,
  `expand`, `visual`, `icon`, `sum`, dimensions, relation create/delete,
  orientation, pre-validation, completion, factor, filename, help field,
  view IDs, symbol and grouping.
- Prefix/suffix: value, text, Sao icon, URL image, colour and border metadata.
- Buttons: state, confirmation, type, keyword, visibility, width and multiple
  selection.

Hierarchical trees start collapsed, load descendants already returned by
Tryton progressively and persist expanded paths in the workspace. With
`tree_state="1"`, closing or switching the tree stores expanded and selected paths in `ir.ui.view_tree_state`. Optional
columns use the Sao hamburger icon. When `expand` is set, flexible column
widths depend on the widget, symbol and expansion factor. Moving or inserting
rows preserves ordered sequence values, including ties resolved by ID. The
ID sort direction determines where new rows belong. With no explicit ID
order, new rows start at the top in a window and at the bottom in a
One2Many. Totals are rendered in a footer. Row and cell
`visual` expressions map to Sao's muted/success/warning/danger states.

## Calendar

`dtstart`, `dtend`, `mode`, `editable`, `color`, `background_color`, `width`
and `height` are parsed. Day, week and month navigation persist their current
date. Events may span dates, show configured fields and use validated dynamic
foreground/background colours. The user can switch the day/week/month mode.
Date-time events use the local time zone and preserve local time when moved.
Window searches filter events overlapping the displayed dates before
counting and paging. The final date is inclusive for dates. Timed events
ending at midnight do not occupy the following day. Clicking a blank day or
time slot starts a draft. Timed day and week views snap to 15 minutes.
Moving or resizing an event in a window saves it immediately. Changes to
events embedded in a One2Many stay in the parent's draft.

## Widget families

The renderer has explicit implementations for:

- text: char, password, text, richtext, HTML, PYSON, email, URL, call and SIP;
- scalar: boolean, integer, float, numeric, timedelta and progress;
- temporal: date, time, datetime and timestamp;
- choice: selection and multiselection;
- relations: many2one, one2one, one2many, many2many and reference;
- payload: binary, image, document and dictionary.

Every editable control posts its value to the workspace even when no
`on_change` is declared. Relation completion calls the related model's
`autocomplete` method with its domain. Open and create actions are available.

## Graph and board

Graph actions support vertical and horizontal bars, lines and pies. Cassini
groups the current result page by the displayed X field, sums Y series or
counts records with `#`, evaluates PYSON domains per record and passes
the series to Plotly. The renderer handles series keys, names, colours,
legend, background, interpolation, fill, empty points and duration labels.
Selecting a point invokes the first matching `graph_open` action with the
grouped records. Pie charts use the first Y series.

A model-less window opens a board. Each action loads its own view with
model access, context, domain, order and limit. Selecting a row refreshes
dependent panels through `_actions`. Panel titles open the corresponding
window. Graphs render in place. Other panel types use a read-only table
preview, with editing and navigation in the full window.

## Field definitions

The client consumes the definitions exported by `fields_get`. Field
construction options such as database indexes, storage, SQL constraints,
getters, setters, searchers and translation lookup remain with Tryton.

- FullText queries pass the search terms directly to the server's full-text
  operator without adding SQL wildcards. Function and MultiValue use the
  definition of their underlying field.
- Char and Text use strip mode, size, help and translations. Char completion
  uses the server's declared dependencies. Rich text has a source-formatting
  toolbar for bold, italic, underline and strike-through.
- Selection and MultiSelection honour sort, selection changes and option
  help. Single selections filter options by domain while retaining the
  current value. References choose an order per target model.
- Relation search applies the field context, historical timestamp,
  search context and search order. Embedded lists enforce size limits.
  One2Many supports `tree`, `form`, `list-form`, `calendar` and `graph`.
  Switching modes keeps pending edits. Cassini opens the record dialog in
  form mode and uses a separate tree for picking a record. Instance buttons
  can modify drafts, including individual rows in a list-form.
  A One2Many field with `product="product,warehouse"` asks for warehouses
  first and then products when the user clicks New. Both must be relation
  fields on the line. Select multiple entries in each search and confirm
  with OK. Two warehouses and three products yield six draft lines. Leaving
  a selection empty keeps that field's default. Without any selections no
  lines are created. Searches retain existing choices across pages. Each
  combination receives defaults, on-change processing and the tree sequence.
  Batches over 1000 lines continue in the same dialog. Save the parent to
  persist the new lines.
  Pre-validation runs when leaving changed child rows and applying dialogs.
- Number, date, time and duration controls use field precision, time format
  and duration converters. Binary and dictionary controls use the filename
  and schema model supplied by the server.

## Search and updates

Date searches accept `today`, `yesterday` and `tomorrow` and their Catalan
and Spanish equivalents. Cassini also accepts signed day, week, month and
year offsets such as `-7d..today`, `..+1w` and `today-1m..`. A date-only
upper bound on a datetime includes the entire local day, even when the
clock changes. A reference search such as `Origin: "Group, Test group"`
uses the translated model label and the record name.

Cassini supplies Tryton with the timestamps read before editing records and
their One2Many lines. A conflicting save preserves the local draft. Views
with `on_write` refresh the affected records in open windows without
overwriting pending changes. Wizards retain their active record and action
context until the next action supplies its own. Chained report downloads
and URLs are collected for the browser.

## Scope

Tryton resolves inherited `data` and `xpath` elements before rendering.
The client uses responsive CSS for alignments, expansion and panel sizing.
The XML `visible` hint prevents deferring an explicitly visible field on
a later page. Cassini defers eligible `loading="lazy"` fields on later
notebook pages and hidden tree columns. Dependencies and fields needed
by editable trees stay available. Embedded lists inherit the relation's
`order` when sorting is reset.

The form field `empty` attribute has no corresponding behaviour in the
8.0 Sao form renderer. Link visibility uses its own `empty="hide"` option.
