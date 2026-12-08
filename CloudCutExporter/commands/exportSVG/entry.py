"""Export SVG command — definition, dialog, and event handlers."""

import adsk.core
import adsk.fusion
import html
import json
import os
import traceback
import importlib

from ... import config

# The geometry/export libraries are loaded on first use (see _load_libs), not at
# import time, so the add-in stays inside Fusion's startup-time budget.
utils = geometry_extractor = path_converter = svg_builder = json_builder = handoff = None
_libs_loaded = False


def _load_libs():
    global utils, geometry_extractor, path_converter, svg_builder, json_builder, handoff, _libs_loaded
    if _libs_loaded:
        return
    from ...lib import utils as _u, geometry_extractor as _g, path_converter as _p
    from ...lib import svg_builder as _s, json_builder as _j, handoff as _h
    from ...lib import two_sided as _t
    if config.DEV_RELOAD:
        # Reload order matters: dependencies first
        for m in (_u, _t, _g, _p, _s, _j, _h):
            importlib.reload(m)
    utils, geometry_extractor, path_converter = _u, _g, _p
    svg_builder, json_builder, handoff = _s, _j, _h
    _libs_loaded = True

# Globals for cleanup
_handlers = []
_buttons = []


def start():
    """Create the Export SVG command and add it to the toolbar."""
    app = adsk.core.Application.get()
    ui = app.userInterface

    cmd_def = ui.commandDefinitions.itemById(config.CMD_EXPORT_SVG_ID)
    if cmd_def:
        cmd_def.deleteMe()

    resource_dir = os.path.join(os.path.dirname(__file__), 'resources')

    cmd_def = ui.commandDefinitions.addButtonDefinition(
        config.CMD_EXPORT_SVG_ID,
        config.CMD_EXPORT_SVG_NAME,
        config.CMD_EXPORT_SVG_DESCRIPTION,
        resource_dir
    )

    on_created = CommandCreatedHandler()
    cmd_def.commandCreated.add(on_created)
    _handlers.append(on_created)

    # Add to all configured toolbar locations
    for workspace_id, tab_id, panel_id in config.TOOLBAR_PLACEMENTS:
        workspace = ui.workspaces.itemById(workspace_id)
        if not workspace:
            continue
        tab = workspace.toolbarTabs.itemById(tab_id)
        if not tab:
            continue
        panel = tab.toolbarPanels.itemById(panel_id)
        if not panel:
            continue
        existing = panel.controls.itemById(config.CMD_EXPORT_SVG_ID)
        if existing:
            existing.deleteMe()
        button = panel.controls.addCommand(cmd_def)
        button.isPromotedByDefault = True
        _buttons.append(button)


def stop():
    """Remove the command from Fusion 360."""
    app = adsk.core.Application.get()
    ui = app.userInterface

    for button in _buttons:
        try:
            button.deleteMe()
        except Exception:
            pass
    _buttons.clear()

    cmd_def = ui.commandDefinitions.itemById(config.CMD_EXPORT_SVG_ID)
    if cmd_def:
        cmd_def.deleteMe()

    _handlers.clear()


class CommandCreatedHandler(adsk.core.CommandCreatedEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            _load_libs()
            cmd = adsk.core.Command.cast(args.command)
            inputs = cmd.commandInputs
            app = adsk.core.Application.get()
            design = adsk.fusion.Design.cast(app.activeProduct)

            if not design:
                app.userInterface.messageBox(
                    'No active Fusion 360 design.\n\n'
                    'Please open a design before exporting.'
                )
                return

            # Export settings go on the first tab; the privacy policy has its own
            inputs = cmd.commandInputs.addTabCommandInput('exportTab', 'Export').children

            # Determine document units
            units_mgr = design.unitsManager
            default_length_unit = units_mgr.defaultLengthUnits
            is_metric = 'mm' in default_length_unit or 'cm' in default_length_unit or 'meter' in default_length_unit

            # Export name: used for saved filenames and CloudCut job names
            doc_name = app.activeDocument.name if app.activeDocument else 'export'
            name_input = inputs.addStringValueInput('exportName', 'Name', doc_name)
            name_input.tooltip = 'Base name for exported files / CloudCut jobs'

            # Body selection input
            body_input = inputs.addSelectionInput(
                'bodySelection',
                'Bodies',
                'Select bodies to export'
            )
            body_input.addSelectionFilter('Bodies')
            body_input.setSelectionLimits(1, 0)  # min 1, no max

            # Pre-populate with currently selected bodies
            sel = app.userInterface.activeSelections
            for i in range(sel.count):
                entity = sel.item(i).entity
                if isinstance(entity, adsk.fusion.BRepBody):
                    body_input.addSelection(entity)

            # Notes on the selected parts (pockets on both faces), filled in
            # whenever the selection changes; hidden when there are none
            notes_box = inputs.addTextBoxCommandInput('partNotes', '', '', 1, True)
            notes_box.isFullWidth = True
            _refresh_part_notes(notes_box, body_input)

            # Units dropdown
            units_dropdown = inputs.addDropDownCommandInput(
                'outputUnits',
                'Output Units',
                adsk.core.DropDownStyles.TextListDropDownStyle
            )
            units_dropdown.listItems.add('Millimeters (mm)', is_metric, '')
            units_dropdown.listItems.add('Inches (in)', not is_metric, '')

            # Output dropdown: send straight to CloudCut, or save files
            format_dropdown = inputs.addDropDownCommandInput(
                'outputFormat',
                'Output',
                adsk.core.DropDownStyles.TextListDropDownStyle
            )
            format_dropdown.listItems.add(OUTPUT_SEND, True, '')
            format_dropdown.listItems.add(OUTPUT_JSON, False, '')
            format_dropdown.listItems.add(OUTPUT_SVG, False, '')

            # Filter section label
            inputs.addTextBoxCommandInput(
                'filterLabel', '', '<b>Filter export by:</b>', 1, True
            )

            # Appearance filter dropdown
            root = design.rootComponent
            appearance_names = set()
            for body in root.bRepBodies:
                appearance_names.add(body.appearance.name)
            for occ in root.allOccurrences:
                for body in occ.bRepBodies:
                    appearance_names.add(body.appearance.name)

            appearance_dropdown = inputs.addDropDownCommandInput(
                'appearanceFilter',
                'Appearances',
                adsk.core.DropDownStyles.CheckBoxDropDownStyle
            )
            appearance_dropdown.listItems.add('All', True, '')
            for name in sorted(appearance_names):
                appearance_dropdown.listItems.add(name, True, '')

            # Thickness filter dropdown (populated dynamically when bodies are selected)
            thickness_dropdown = inputs.addDropDownCommandInput(
                'thicknessFilter',
                'Thicknesses',
                adsk.core.DropDownStyles.CheckBoxDropDownStyle
            )

            # Pre-populate if bodies are already selected
            _rebuild_thickness_dropdown(thickness_dropdown, body_input)

            # Privacy tab: what is sent, and a link to the policy
            privacy = cmd.commandInputs.addTabCommandInput('privacyTab', 'Privacy').children
            privacy.addTextBoxCommandInput(
                'privacyLink', '',
                'Send to CloudCut uploads the selected geometry to CloudCut.<br><br>'
                '<a href="{0}">Privacy policy</a>'.format(config.PRIVACY_URL),
                5, True
            )

            # About tab: version and links
            about = cmd.commandInputs.addTabCommandInput('aboutTab', 'About').children
            about.addTextBoxCommandInput(
                'aboutText', '',
                '<b>{0}</b> v{1}<br><br>'
                '<a href="{2}">CloudCut website</a><br>'
                '<a href="{3}">CloudCut Workshop</a>'.format(
                    config.PRODUCT_NAME, config.VERSION, config.WEBSITE_URL, config.WORKSHOP_URL),
                5, True
            )

            # Help button in the dialog's lower-left corner
            cmd.helpFile = config.HELP_FILE

            # Connect event handlers
            on_input_changed = InputChangedHandler()
            cmd.inputChanged.add(on_input_changed)
            _handlers.append(on_input_changed)
            on_validate = ValidateInputsHandler()
            cmd.validateInputs.add(on_validate)
            _handlers.append(on_validate)

            on_execute = ExecuteHandler()
            cmd.execute.add(on_execute)
            _handlers.append(on_execute)

            on_destroy = DestroyHandler()
            cmd.destroy.add(on_destroy)
            _handlers.append(on_destroy)

        except Exception:
            app = adsk.core.Application.get()
            app.userInterface.messageBox(
                'Command creation failed:\n{}'.format(traceback.format_exc())
            )


def _selected_bodies(body_input):
    bodies = []
    for i in range(body_input.selectionCount):
        entity = body_input.selection(i).entity
        if isinstance(entity, adsk.fusion.BRepBody):
            bodies.append(entity)
    return bodies


def _refresh_part_notes(notes_box, body_input):
    """Show what export will do differently for the selected parts.

    Parts with pockets on both faces are laid with the busier face up and
    their underside pockets aren't cut; say so before the user exports.
    """
    lines = []
    for body in _selected_bodies(body_input):
        try:
            notes = geometry_extractor.part_notes(body)
        except Exception:
            utils.log('Part notes failed: {}'.format(traceback.format_exc()))
            continue
        name = body.name if body.name else body.parentComponent.name
        for note in notes:
            # formattedText is HTML: body names are the user's own text
            lines.append('<b>{}</b>: {}'.format(html.escape(name), html.escape(note)))
    notes_box.formattedText = '<br>'.join(lines)
    notes_box.numRows = min(max(len(lines) * 2, 1), 8)
    notes_box.isVisible = bool(lines)


def _rebuild_thickness_dropdown(thickness_dropdown, body_input):
    """Rebuild the thickness checkbox dropdown from the currently selected bodies."""
    app = adsk.core.Application.get()
    design = adsk.fusion.Design.cast(app.activeProduct)

    # Determine display unit from the units dropdown
    inputs = thickness_dropdown.parentCommandInput or None
    output_unit = 'in'
    try:
        units_dropdown = thickness_dropdown.commandInputs.itemById('outputUnits')
        if units_dropdown and 'mm' in units_dropdown.selectedItem.name:
            output_unit = 'mm'
    except Exception:
        # Fall back to design units
        if design:
            default_unit = design.unitsManager.defaultLengthUnits
            if 'mm' in default_unit or 'cm' in default_unit or 'meter' in default_unit:
                output_unit = 'mm'

    # Clear existing items
    items = thickness_dropdown.listItems
    for i in range(items.count - 1, -1, -1):
        items.item(i).deleteMe()

    # Gather selected bodies
    bodies = []
    for i in range(body_input.selectionCount):
        entity = body_input.selection(i).entity
        if isinstance(entity, adsk.fusion.BRepBody):
            bodies.append(entity)

    if not bodies:
        return

    # Compute unique thicknesses
    thicknesses = set()
    for body in bodies:
        t = geometry_extractor.get_body_thickness(body)
        if t is None:
            t = 0.0
        thicknesses.add(round(t, 4))

    # Add "All" + individual thicknesses, all checked
    if len(thicknesses) > 1:
        thickness_dropdown.listItems.add('All', True, '')
    for t_cm in sorted(thicknesses):
        if output_unit == 'mm':
            label = '{:.3f} mm'.format(t_cm * 10)
        else:
            label = '{:.4f} in'.format(t_cm / 2.54)
        thickness_dropdown.listItems.add(label, True, '')


_prev_all_state = {}  # dropdown id -> bool


def _handle_all_toggle(dropdown):
    """Handle 'All' checkbox toggle logic for a CheckBoxDropDown."""
    items = dropdown.listItems
    if items.count < 2:
        return

    all_item = items.item(0)
    if all_item.name != 'All':
        return

    individual_items = [items.item(i) for i in range(1, items.count)]
    prev_all = _prev_all_state.get(dropdown.id, True)
    curr_all = all_item.isSelected

    if curr_all != prev_all:
        # User toggled "All" — apply to all individuals
        for item in individual_items:
            item.isSelected = curr_all
    else:
        # User toggled an individual — sync "All" to match
        all_item.isSelected = all(
            item.isSelected for item in individual_items
        )

    _prev_all_state[dropdown.id] = all_item.isSelected


class InputChangedHandler(adsk.core.InputChangedEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            changed_input = args.input
            inputs = args.inputs

            if changed_input.id == 'bodySelection':
                # Rebuild thickness dropdown when body selection changes
                thickness_dropdown = inputs.itemById('thicknessFilter')
                body_input = inputs.itemById('bodySelection')
                if thickness_dropdown and body_input:
                    _rebuild_thickness_dropdown(thickness_dropdown, body_input)
                notes_box = inputs.itemById('partNotes')
                if notes_box and body_input:
                    _refresh_part_notes(notes_box, body_input)
                return

            if changed_input.id in ('appearanceFilter', 'thicknessFilter'):
                _handle_all_toggle(changed_input)

        except Exception:
            pass


class ValidateInputsHandler(adsk.core.ValidateInputsEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            inputs = args.inputs
            body_input = inputs.itemById('bodySelection')

            name_input = inputs.itemById('exportName')

            # Must have at least one body selected and a non-empty name
            args.areInputsValid = (
                body_input.selectionCount >= 1
                and bool(_clean_export_name(name_input.value))
            )

        except Exception:
            args.areInputsValid = False


# Output choices. Fusion command dialogs have a single OK button, so sending
# to CloudCut vs saving files is picked in the Output dropdown.
OUTPUT_SEND = 'Send to CloudCut'
OUTPUT_JSON = 'Save JSON file'
OUTPUT_SVG = 'Save SVG file'

_NO_GEOMETRY_MSG = (
    'No exportable geometry found.\n\n'
    'The exporter looks for planar faces on the selected bodies. '
    'Make sure your design contains extruded flat parts.'
)


_INVALID_NAME_CHARS = '<>:"/\\|?*'


def _skipped_text(skipped):
    """'\n\nLeft out: ...' for bodies that can't be cut from a sheet."""
    if not skipped:
        return ''
    return '\n\nLeft out:\n' + '\n'.join(
        '  {}: {}'.format(name, reason) for name, reason in skipped)


def _clean_export_name(name):
    """Strip characters that aren't allowed in filenames on macOS/Windows."""
    cleaned = ''.join('_' if c in _INVALID_NAME_CHARS else c for c in name)
    return cleaned.strip().rstrip('.')


def _thickness_tag(label):
    """'0.7500 in' -> '0.7500in', as used in file and job names."""
    return label.replace(' ', '')


def _build_groups(export_groups, output_unit, export_format, skipped=None):
    """Build one document per thickness group.

    Returns [(label, content, component_count)] for the groups that have
    exportable geometry, in label order. Bodies that can't be cut from a
    sheet are appended to `skipped` as (name, reason).
    """
    built = []
    for label, group_bodies in sorted(export_groups.items()):
        utils.log('Building {} for thickness {} ({} bodies, {})...'.format(
            export_format.upper(), label, len(group_bodies), output_unit))

        components = geometry_extractor.extract_from_bodies(group_bodies, skipped)
        if not components:
            utils.log('No exportable geometry for thickness {}, skipping.'.format(label))
            continue

        # Stock thickness comes from the first body in the group
        group_thickness_cm = geometry_extractor.get_body_thickness(group_bodies[0]) or 0

        if export_format == 'json':
            content = json_builder.build_json(components, output_unit, group_thickness_cm)
        else:
            content = svg_builder.build_svg(components, output_unit, group_thickness_cm)
        built.append((label, content, len(components)))
    return built


def _send_export(ui, doc_name, export_groups, output_unit):
    """Send to CloudCut: POST every thickness group as one handoff, then open
    the shop link in the browser, where the signed-in user claims the jobs."""
    skipped = []
    built = _build_groups(export_groups, output_unit, 'json', skipped)
    if not built:
        ui.messageBox(_NO_GEOMETRY_MSG + _skipped_text(skipped))
        return

    files = [
        {'name': '{}_{}'.format(doc_name, _thickness_tag(label)), 'content': json.loads(content)}
        for label, content, _count in built
    ]

    progress = ui.createProgressDialog()
    progress.isCancelButtonShown = False
    progress.show('CloudCut', 'Sending to CloudCut...', 0, 1, 0)
    adsk.doEvents()
    url, error = None, None
    try:
        url = handoff.send_handoff(files)
    except handoff.SendError as e:
        error = e
    finally:
        progress.hide()

    if error:
        utils.log('Send to CloudCut failed: {}'.format(error))
        choice = ui.messageBox(
            '{}\n\nSave the export as JSON files instead?'.format(error),
            'Send to CloudCut',
            adsk.core.MessageBoxButtonTypes.YesNoButtonType,
            adsk.core.MessageBoxIconTypes.WarningIconType
        )
        if choice == adsk.core.DialogResults.DialogYes:
            _save_export(ui, doc_name, export_groups, output_unit, 'json', built)
        return

    utils.log('Sent {} file(s) to CloudCut: {}'.format(len(files), url))
    import webbrowser
    webbrowser.open(url)


def _save_export(ui, doc_name, export_groups, output_unit, export_format, built=None):
    """Save one file per thickness group under a user-picked base name."""
    file_ext = '.' + export_format
    format_label = export_format.upper()

    # Show file save dialog (user picks base filename)
    file_dialog = ui.createFileDialog()
    file_dialog.isMultiSelectEnabled = False
    file_dialog.title = 'Save {} File'.format(format_label)
    file_dialog.filter = '{} Files (*{})'.format(format_label, file_ext)
    file_dialog.initialFilename = doc_name + file_ext

    if file_dialog.showSave() != adsk.core.DialogResults.DialogOK:
        return

    base_path = file_dialog.filename
    if base_path.lower().endswith(file_ext):
        base_path = base_path[:-len(file_ext)]

    # Debug report covers every body being exported
    all_debug_path = base_path + '_debug.txt'
    try:
        all_bodies = [b for group in export_groups.values() for b in group]
        geometry_extractor.dump_debug_report(all_bodies, all_debug_path)
    except Exception:
        utils.log('Warning: debug report failed: {}'.format(traceback.format_exc()))

    skipped = []
    if built is None:
        built = _build_groups(export_groups, output_unit, export_format, skipped)
    if not built:
        ui.messageBox('{}{}\n\nA debug report was saved to:\n{}'.format(
            _NO_GEOMETRY_MSG, _skipped_text(skipped), all_debug_path))
        return

    # One file per thickness: base_0.75in.json or base_19.05mm.json
    exported_files = []
    for label, content, comp_count in built:
        file_path = '{}_{}{}'.format(base_path, _thickness_tag(label), file_ext)
        try:
            with open(file_path, 'w', encoding='utf-8') as f:
                f.write(content)
            exported_files.append((file_path, comp_count))
        except (IOError, OSError) as e:
            ui.messageBox(
                'Failed to write {} file:\n{}\n\n'
                'Check file permissions and path.'.format(format_label, str(e))
            )

    if not exported_files:
        return

    # Summary
    summary_lines = ['{} exported successfully!\n'.format(format_label)]
    for fp, comp_count in exported_files:
        summary_lines.append('  {} ({} components)'.format(
            os.path.basename(fp), comp_count))
    if skipped:
        summary_lines.append(_skipped_text(skipped).rstrip())
    summary_lines.append('\nDebug report: {}'.format(all_debug_path))
    summary_lines.append('\nOpen CloudCut to continue?')

    utils.log('Export complete: {} file(s)'.format(len(exported_files)))
    result = ui.messageBox(
        '\n'.join(summary_lines),
        'Export Complete',
        adsk.core.MessageBoxButtonTypes.OKCancelButtonType,
        adsk.core.MessageBoxIconTypes.QuestionIconType
    )
    if result == adsk.core.DialogResults.DialogOK:
        import webbrowser
        webbrowser.open('https://app.cloudcut.cam')


class ExecuteHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        try:
            _load_libs()
            app = adsk.core.Application.get()
            ui = app.userInterface
            design = adsk.fusion.Design.cast(app.activeProduct)
            inputs = args.command.commandInputs

            # Gather inputs
            body_input = inputs.itemById('bodySelection')
            units_dropdown = inputs.itemById('outputUnits')
            format_dropdown = inputs.itemById('outputFormat')

            bodies = []
            for i in range(body_input.selectionCount):
                entity = body_input.selection(i).entity
                if isinstance(entity, adsk.fusion.BRepBody):
                    bodies.append(entity)

            if not bodies:
                ui.messageBox('No bodies selected.')
                return

            # Filter bodies by appearance
            appearance_dropdown = inputs.itemById('appearanceFilter')
            checked_appearances = set()
            items = appearance_dropdown.listItems
            for i in range(1, items.count):  # skip "All"
                if items.item(i).isSelected:
                    checked_appearances.add(items.item(i).name)

            bodies = [b for b in bodies if b.appearance.name in checked_appearances]

            if not bodies:
                ui.messageBox('No bodies match the selected appearances.')
                return

            # Determine output unit
            selected_unit = units_dropdown.selectedItem.name
            output_unit = 'mm' if 'mm' in selected_unit else 'in'

            # Read checked thicknesses from the dropdown
            thickness_dropdown = inputs.itemById('thicknessFilter')
            checked_labels = set()
            t_items = thickness_dropdown.listItems
            for i in range(t_items.count):
                item = t_items.item(i)
                if item.name != 'All' and item.isSelected:
                    checked_labels.add(item.name)

            # Group bodies by thickness
            thickness_groups = {}  # label -> list of bodies
            for body in bodies:
                t = geometry_extractor.get_body_thickness(body)
                if t is None:
                    t = 0.0
                t_rounded = round(t, 4)
                if output_unit == 'mm':
                    label = '{:.3f} mm'.format(t_rounded * 10)
                else:
                    label = '{:.4f} in'.format(t_rounded / 2.54)
                thickness_groups.setdefault(label, []).append(body)

            # Keep only groups whose label is checked
            export_groups = {
                label: group for label, group in thickness_groups.items()
                if label in checked_labels
            }

            if not export_groups:
                ui.messageBox('No bodies match the selected thicknesses.')
                return

            doc_name = _clean_export_name(inputs.itemById('exportName').value) or 'export'
            output_choice = format_dropdown.selectedItem.name

            if output_choice == OUTPUT_SEND:
                _send_export(ui, doc_name, export_groups, output_unit)
            else:
                export_format = 'svg' if output_choice == OUTPUT_SVG else 'json'
                _save_export(ui, doc_name, export_groups, output_unit, export_format)

        except Exception:
            app = adsk.core.Application.get()
            err_msg = traceback.format_exc()
            # Try to mention debug report path if we got that far
            extra = ''
            try:
                if all_debug_path:
                    extra = '\n\nDebug report: {}'.format(all_debug_path)
            except NameError:
                pass
            app.userInterface.messageBox(
                'Export failed:\n{}{}'.format(err_msg, extra)
            )


class DestroyHandler(adsk.core.CommandEventHandler):
    def __init__(self):
        super().__init__()

    def notify(self, args):
        # Clean up command-specific resources if needed
        pass
