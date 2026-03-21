"""
domains_dialog.py  --  Workspace Domains Viewer / Editor
Equivalent of ArcCatalog's Workspace Domains dialog (fully editable).
Apply pushes changes to the in-memory engine AND re-applies widgets to layers.
"""

import os
import copy
import logging

from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QSplitter,
    QTableWidget, QTableWidgetItem, QLabel,
    QPushButton, QGroupBox, QFormLayout, QLineEdit,
    QHeaderView, QAbstractItemView, QFrame,
    QComboBox, QMessageBox,
)
from qgis.PyQt.QtCore import Qt

from .gdb_engine import save_project_domain_overrides, register_engine

log = logging.getLogger("GDBEngine")

FIELD_TYPES    = ["Double", "Float", "Integer", "Long", "Short",
                  "SmallInteger", "String", "Date", "OID", "Geometry", "Blob"]
DOMAIN_TYPES   = ["CodedValue", "Range"]
SPLIT_POLICIES = ["DefaultValue", "Duplicate", "GeometryRatio"]
MERGE_POLICIES = ["DefaultValue", "SumValues", "AreaWeighted"]


class WorkspaceDomainsDialog(QDialog):

    def __init__(self, engine, all_engines=None, parent=None):
        """
        Parameters
        ----------
        engine : GDBEngine
            The engine whose domains to show initially.
        all_engines : dict | None
            gdb_path -> GDBEngine mapping (for re-applying widgets).
        parent : QWidget | None
        """
        super().__init__(parent)
        self.engine      = engine
        self._all_engines = all_engines or {}
        self.domains     = self._decorate_domains(engine.export_domains_meta())
        self._dirty      = False
        self._current_idx = None

        gdb_name = os.path.basename(engine.gdb_path)
        self.setWindowTitle(f"Workspace Domains \u2014 {gdb_name}")
        self.setMinimumSize(860, 580)
        self.resize(960, 660)
        self._setup_ui(gdb_name)
        self._load_domain_list()
        if self.domain_table.rowCount() > 0:
            self.domain_table.selectRow(0)

    # ------------------------------------------------------------------ UI --
    def _setup_ui(self, gdb_name):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(8)

        # Title bar
        title_lbl = QLabel(f"  Domains  \u2014  {gdb_name}")
        title_lbl.setStyleSheet(
            "background:#2c5f8a; color:white; padding:6px 10px; "
            "font-weight:bold; font-size:13px; border-radius:3px;"
        )
        main_layout.addWidget(title_lbl)

        # Splitter
        splitter = QSplitter(Qt.Horizontal)
        main_layout.addWidget(splitter, 1)

        # -- LEFT: domain list -----------------------------------------------
        left_frame = QFrame()
        left_layout = QVBoxLayout(left_frame)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(4)

        left_lbl = QLabel("Domain Name")
        left_lbl.setStyleSheet(
            "background:#dce9f5; color:#1a3a5c; padding:4px 8px; "
            "font-weight:bold; border-radius:2px;"
        )
        left_layout.addWidget(left_lbl)

        self.domain_table = QTableWidget()
        self.domain_table.setColumnCount(2)
        self.domain_table.setHorizontalHeaderLabels(["Domain Name", "Description"])
        self.domain_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.Stretch)
        self.domain_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
        self.domain_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.domain_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.domain_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.domain_table.verticalHeader().setVisible(False)
        self.domain_table.setAlternatingRowColors(True)
        self.domain_table.setStyleSheet(self._table_style())
        self.domain_table.selectionModel().currentRowChanged.connect(
            self._on_domain_selected)
        left_layout.addWidget(self.domain_table)

        # Domain add / delete buttons
        dom_btn_row = QHBoxLayout()
        self.add_domain_btn = QPushButton("\uff0b  Add Domain")
        self.del_domain_btn = QPushButton("\uff0d  Delete Domain")
        for btn in (self.add_domain_btn, self.del_domain_btn):
            btn.setStyleSheet(self._small_btn_style())
        self.add_domain_btn.clicked.connect(self._add_domain)
        self.del_domain_btn.clicked.connect(self._delete_domain)
        dom_btn_row.addWidget(self.add_domain_btn)
        dom_btn_row.addWidget(self.del_domain_btn)
        left_layout.addLayout(dom_btn_row)

        splitter.addWidget(left_frame)

        # -- RIGHT: domain detail --------------------------------------------
        right_frame = QFrame()
        right_layout = QVBoxLayout(right_frame)
        right_layout.setContentsMargins(6, 0, 0, 0)
        right_layout.setSpacing(8)

        # Domain Properties group
        props_group = QGroupBox("Domain Properties")
        props_group.setStyleSheet(self._group_style())
        props_layout = QFormLayout(props_group)
        props_layout.setSpacing(6)
        props_layout.setLabelAlignment(Qt.AlignRight)

        self.prop_name  = QLineEdit()
        self.prop_desc  = QLineEdit()
        self.prop_fieldtype = QComboBox()
        self.prop_fieldtype.addItems(FIELD_TYPES)
        self.prop_domtype = QComboBox()
        self.prop_domtype.addItems(DOMAIN_TYPES)
        self.prop_split = QComboBox()
        self.prop_split.addItems(SPLIT_POLICIES)
        self.prop_merge = QComboBox()
        self.prop_merge.addItems(MERGE_POLICIES)

        # Range fields (shown only when domain_type == Range)
        self.prop_min = QLineEdit()
        self.prop_max = QLineEdit()
        self.prop_min.setPlaceholderText("Minimum value")
        self.prop_max.setPlaceholderText("Maximum value")

        edit_style = (
            "background:white; border:1px solid #b0c4d8; "
            "border-radius:3px; padding:3px 6px; color:#111;"
        )
        combo_style = (
            "QComboBox { background:white; border:1px solid #b0c4d8; "
            "border-radius:3px; padding:3px 6px; } "
            "QComboBox::drop-down { border:none; } "
        )
        for le in (self.prop_name, self.prop_desc, self.prop_min, self.prop_max):
            le.setStyleSheet(edit_style)
        for cb in (self.prop_fieldtype, self.prop_domtype,
                   self.prop_split, self.prop_merge):
            cb.setStyleSheet(combo_style)

        # Wire changes
        self.prop_name.editingFinished.connect(self._sync_name_to_data)
        self.prop_desc.editingFinished.connect(self._sync_props_to_data)
        self.prop_fieldtype.currentTextChanged.connect(self._sync_props_to_data)
        self.prop_domtype.currentTextChanged.connect(self._on_domtype_changed)
        self.prop_split.currentTextChanged.connect(self._sync_props_to_data)
        self.prop_merge.currentTextChanged.connect(self._sync_props_to_data)
        self.prop_min.editingFinished.connect(self._sync_props_to_data)
        self.prop_max.editingFinished.connect(self._sync_props_to_data)

        props_layout.addRow("Name:",         self.prop_name)
        props_layout.addRow("Description:",  self.prop_desc)
        props_layout.addRow("Field Type:",   self.prop_fieldtype)
        props_layout.addRow("Domain Type:",  self.prop_domtype)
        props_layout.addRow("Split policy:", self.prop_split)
        props_layout.addRow("Merge policy:", self.prop_merge)

        # Range-specific rows
        self._min_label = QLabel("Min Value:")
        self._max_label = QLabel("Max Value:")
        props_layout.addRow(self._min_label, self.prop_min)
        props_layout.addRow(self._max_label, self.prop_max)

        right_layout.addWidget(props_group)

        # Coded Values section
        coded_header = QHBoxLayout()
        self._coded_lbl = QLabel("Coded Values:")
        self._coded_lbl.setStyleSheet(
            "background:#dce9f5; color:#1a3a5c; padding:4px 8px; "
            "font-weight:bold; border-radius:2px;"
        )
        coded_header.addWidget(self._coded_lbl)
        coded_header.addStretch()

        self.add_cv_btn = QPushButton("\uff0b Add")
        self.del_cv_btn = QPushButton("\uff0d Delete")
        for btn in (self.add_cv_btn, self.del_cv_btn):
            btn.setStyleSheet(self._small_btn_style())
        self.add_cv_btn.clicked.connect(self._add_coded_value)
        self.del_cv_btn.clicked.connect(self._delete_coded_value)
        coded_header.addWidget(self.add_cv_btn)
        coded_header.addWidget(self.del_cv_btn)
        right_layout.addLayout(coded_header)

        self.coded_table = QTableWidget()
        self.coded_table.setColumnCount(2)
        self.coded_table.setHorizontalHeaderLabels(["Code", "Description"])
        self.coded_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeToContents)
        self.coded_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch)
        self.coded_table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        self.coded_table.verticalHeader().setVisible(False)
        self.coded_table.setAlternatingRowColors(True)
        self.coded_table.setStyleSheet(self._table_style())
        self.coded_table.itemChanged.connect(self._sync_coded_values_to_data)
        right_layout.addWidget(self.coded_table, 1)

        splitter.addWidget(right_frame)
        splitter.setSizes([320, 580])

        # -- Bottom bar ------------------------------------------------------
        bottom = QHBoxLayout()
        self.count_lbl = QLabel(f"Total domains: {len(self.domains)}")
        self.count_lbl.setStyleSheet("color:#555; font-size:11px;")
        bottom.addWidget(self.count_lbl)
        bottom.addStretch()

        note_lbl = QLabel(
            "Domain edits are saved in the current QGIS project and reapplied "
            "to this GDB when the project is reopened.")
        note_lbl.setStyleSheet("color:#666; font-size:11px;")
        bottom.addWidget(note_lbl)
        bottom.addStretch()

        self.apply_btn = QPushButton("Apply")
        self.apply_btn.setStyleSheet(
            self._primary_btn_style("#3a8a3a", "#256025"))
        self.apply_btn.clicked.connect(self._apply_changes)

        cancel_btn = QPushButton("Cancel")
        cancel_btn.setStyleSheet(self._primary_btn_style("#888", "#555"))
        cancel_btn.clicked.connect(self.reject)

        close_btn = QPushButton("OK")
        close_btn.setStyleSheet(
            self._primary_btn_style("#2c5f8a", "#1a3a5c"))
        close_btn.clicked.connect(self._ok_clicked)

        for btn in (self.apply_btn, cancel_btn, close_btn):
            bottom.addWidget(btn)

        main_layout.addLayout(bottom)

    # -----------------------------------------------------------  Load data --

    def _load_domain_list(self):
        self.domain_table.blockSignals(True)
        self.domain_table.setRowCount(len(self.domains))
        for row, d in enumerate(self.domains):
            name_item = QTableWidgetItem(d['name'])
            desc_item = QTableWidgetItem(d.get('description', ''))
            name_item.setData(Qt.UserRole, row)
            self.domain_table.setItem(row, 0, name_item)
            self.domain_table.setItem(row, 1, desc_item)
        self.domain_table.resizeRowsToContents()
        self.domain_table.blockSignals(False)
        self._update_count_label()

    def _populate_detail(self, idx):
        """Fill the right panel with data from self.domains[idx]."""
        d = self.domains[idx]
        self._current_idx = idx

        for w in (self.prop_name, self.prop_desc, self.prop_min, self.prop_max,
                  self.prop_fieldtype, self.prop_domtype,
                  self.prop_split, self.prop_merge):
            w.blockSignals(True)

        self.prop_name.setText(d['name'])
        self.prop_desc.setText(d.get('description', ''))
        self._set_combo(self.prop_fieldtype, d.get('field_type', 'String'))
        self._set_combo(self.prop_domtype,   d.get('domain_type', 'CodedValue'))
        self._set_combo(self.prop_split,     d.get('split', 'DefaultValue'))
        self._set_combo(self.prop_merge,     d.get('merge', 'DefaultValue'))
        self.prop_min.setText(d.get('min_value', '') or '')
        self.prop_max.setText(d.get('max_value', '') or '')

        for w in (self.prop_name, self.prop_desc, self.prop_min, self.prop_max,
                  self.prop_fieldtype, self.prop_domtype,
                  self.prop_split, self.prop_merge):
            w.blockSignals(False)

        # Show / hide range vs coded-value sections
        is_range = d.get('domain_type', 'CodedValue') == 'Range'
        self._toggle_range_ui(is_range)

        # Coded values
        self.coded_table.blockSignals(True)
        vals = d.get('coded_values', [])
        self.coded_table.setRowCount(len(vals))
        for r, cv in enumerate(vals):
            self.coded_table.setItem(
                r, 0, QTableWidgetItem(cv.get('code', '')))
            self.coded_table.setItem(
                r, 1, QTableWidgetItem(cv.get('description', '')))
        self.coded_table.resizeRowsToContents()
        self.coded_table.blockSignals(False)

        self._update_count_label()

    def _toggle_range_ui(self, is_range):
        """Show range min/max fields or coded-values table."""
        self.prop_min.setVisible(is_range)
        self.prop_max.setVisible(is_range)
        self._min_label.setVisible(is_range)
        self._max_label.setVisible(is_range)
        self._coded_lbl.setVisible(not is_range)
        self.coded_table.setVisible(not is_range)
        self.add_cv_btn.setVisible(not is_range)
        self.del_cv_btn.setVisible(not is_range)

    # --------------------------------------------------------  Sync helpers --

    def _sync_name_to_data(self):
        if self._current_idx is None:
            return
        new_name = self.prop_name.text().strip()
        if not new_name:
            self.prop_name.setText(self.domains[self._current_idx]['name'])
            return
        if self._is_duplicate_name(new_name, ignore_idx=self._current_idx):
            QMessageBox.warning(
                self, "Duplicate Domain Name",
                f"A domain named '{new_name}' already exists.\n"
                "Each domain name must be unique.")
            self.prop_name.setText(self.domains[self._current_idx]['name'])
            return
        self.domains[self._current_idx]['name'] = new_name
        row = self.domain_table.currentRow()
        if row >= 0:
            item = self.domain_table.item(row, 0)
            if item:
                item.setText(new_name)
        self._dirty = True

    def _sync_props_to_data(self):
        if self._current_idx is None:
            return
        d = self.domains[self._current_idx]
        d['description'] = self.prop_desc.text()
        d['field_type']  = self.prop_fieldtype.currentText()
        d['domain_type'] = self.prop_domtype.currentText()
        d['split']       = self.prop_split.currentText()
        d['merge']       = self.prop_merge.currentText()
        d['min_value']   = self.prop_min.text().strip() or None
        d['max_value']   = self.prop_max.text().strip() or None
        # Refresh description column in left table
        row = self.domain_table.currentRow()
        if row >= 0:
            item = self.domain_table.item(row, 1)
            if item:
                item.setText(d['description'])
        self._dirty = True

    def _on_domtype_changed(self, text):
        """Switch between coded-value and range UI."""
        self._toggle_range_ui(text == 'Range')
        self._sync_props_to_data()

    def _sync_coded_values_to_data(self):
        if self._current_idx is None:
            return
        vals = []
        for r in range(self.coded_table.rowCount()):
            code_item = self.coded_table.item(r, 0)
            desc_item = self.coded_table.item(r, 1)
            vals.append({
                'code':        code_item.text() if code_item else '',
                'description': desc_item.text() if desc_item else '',
            })
        self.domains[self._current_idx]['coded_values'] = vals
        self._update_count_label()
        self._dirty = True

    # -------------------------------------------------------  Event handlers --

    def _on_domain_selected(self, current, _previous):
        if not current.isValid():
            return
        row = current.row()
        name_item = self.domain_table.item(row, 0)
        if not name_item:
            return
        idx = name_item.data(Qt.UserRole)
        if idx is not None and 0 <= idx < len(self.domains):
            self._populate_detail(idx)

    def _add_domain(self):
        next_num = 1
        existing = {d['name'].lower() for d in self.domains}
        while f"newdomain{next_num}" in existing:
            next_num += 1

        new_domain = {
            'name':         f"NewDomain{next_num}",
            'description':  '',
            'field_type':   'String',
            'domain_type':  'CodedValue',
            'split':        'DefaultValue',
            'merge':        'DefaultValue',
            'coded_values': [],
            '_original_name': None,
        }
        self.domains.append(new_domain)
        new_row = len(self.domains) - 1
        self.domain_table.insertRow(new_row)
        name_item = QTableWidgetItem(new_domain['name'])
        name_item.setData(Qt.UserRole, new_row)
        self.domain_table.setItem(new_row, 0, name_item)
        self.domain_table.setItem(new_row, 1, QTableWidgetItem(''))
        self.domain_table.selectRow(new_row)
        self.prop_name.setFocus()
        self.prop_name.selectAll()
        self._dirty = True

    def _delete_domain(self):
        row = self.domain_table.currentRow()
        if row < 0:
            return
        name_item = self.domain_table.item(row, 0)
        name = name_item.text() if name_item else 'this domain'
        idx = name_item.data(Qt.UserRole) if name_item else None
        original_name = None
        if idx is not None and 0 <= idx < len(self.domains):
            original_name = self.domains[idx].get('_original_name') or name
        usage = self.engine.domain_usage(original_name)
        details = []
        if usage['fields']:
            details.append(f"{len(usage['fields'])} field reference(s)")
        if usage['subtypes']:
            details.append(f"{len(usage['subtypes'])} subtype reference(s)")
        usage_msg = (
            "\n\nDeleting it will remove those references from the current project."
            if details else "")
        reply = QMessageBox.question(
            self, "Delete Domain",
            f"Delete domain '{name}'?"
            f"{(' It is used by ' + ' and '.join(details) + '.') if details else ''}"
            f"{usage_msg}",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if reply != QMessageBox.Yes:
            return
        if idx is not None and 0 <= idx < len(self.domains):
            self.domains.pop(idx)
        self.domain_table.removeRow(row)
        # Re-number UserRole indices
        for r in range(self.domain_table.rowCount()):
            item = self.domain_table.item(r, 0)
            if item:
                item.setData(Qt.UserRole, r)
        self._current_idx = None
        self.coded_table.setRowCount(0)
        if self.domain_table.rowCount() > 0:
            self.domain_table.selectRow(
                min(row, self.domain_table.rowCount() - 1))
        self._dirty = True

    def _add_coded_value(self):
        if self._current_idx is None:
            return
        self.coded_table.blockSignals(True)
        new_row = self.coded_table.rowCount()
        self.coded_table.insertRow(new_row)
        self.coded_table.setItem(new_row, 0, QTableWidgetItem(""))
        self.coded_table.setItem(new_row, 1, QTableWidgetItem(""))
        self.coded_table.blockSignals(False)
        self.coded_table.editItem(self.coded_table.item(new_row, 0))
        self._sync_coded_values_to_data()

    def _delete_coded_value(self):
        rows = sorted(
            set(i.row() for i in self.coded_table.selectedItems()),
            reverse=True)
        if not rows:
            return
        self.coded_table.blockSignals(True)
        for r in rows:
            self.coded_table.removeRow(r)
        self.coded_table.blockSignals(False)
        self._sync_coded_values_to_data()

    # -------------------------------------------------------  Apply / Close --

    def _apply_changes(self):
        """Push changes to the shared engine and persist them in the project."""
        cleaned = self._validated_domains()
        if cleaned is None:
            return False

        rename_map = {}
        deleted = set()
        for d in self.domains:
            old_name = d.get('_original_name')
            if old_name and not any(
                    cd.get('_original_name') == old_name for cd in cleaned):
                deleted.add(old_name)

        for d in cleaned:
            old_name = d.get('_original_name')
            if old_name and old_name != d['name']:
                rename_map[old_name] = d['name']

        if rename_map:
            self.engine.remap_domain_references(rename_map)
        for domain_name in deleted:
            self.engine.remove_domain_references(domain_name)

        final_domains = []
        for d in cleaned:
            final_domains.append({
                'name': d['name'],
                'description': d.get('description', ''),
                'field_type': d.get('field_type', 'String'),
                'domain_type': d.get('domain_type', 'CodedValue'),
                'split': d.get('split', 'DefaultValue'),
                'merge': d.get('merge', 'DefaultValue'),
                'min_value': d.get('min_value'),
                'max_value': d.get('max_value'),
                'coded_values': copy.deepcopy(d.get('coded_values', [])),
            })

        self.engine.set_domains_meta(final_domains)
        register_engine(self.engine)

        # Re-apply widgets to all layers that use this GDB
        try:
            from qgis.core import QgsProject, QgsVectorLayer
            from .gdb_engine import get_gdb_path
            from .layer_fix import configure_layer
            for layer in QgsProject.instance().mapLayers().values():
                if not isinstance(layer, QgsVectorLayer):
                    continue
                gp = get_gdb_path(layer)
                if gp == self.engine.gdb_path:
                    configure_layer(layer, self.engine, force_renderer=True)
        except Exception as e:
            log.warning("Could not re-apply widgets after domain edit: %s", e)

        saved = save_project_domain_overrides(
            self.engine.gdb_path, final_domains)
        if not saved:
            log.warning("Could not persist project-level domain overrides for %s",
                        self.engine.gdb_path)

        self.domains = self._decorate_domains(self.engine.export_domains_meta())
        self._load_domain_list()
        if self.domain_table.rowCount() > 0:
            self.domain_table.selectRow(0)

        self._dirty = False
        QMessageBox.information(
            self, "Applied",
            "Domain changes applied, widgets refreshed, and overrides saved "
            "in the current QGIS project.")
        return True

    def _ok_clicked(self):
        if not self._dirty:
            self.accept()
            return
        if self._apply_changes():
            self.accept()

    def closeEvent(self, event):
        if self._dirty:
            reply = QMessageBox.question(
                self, "Unsaved Changes",
                "You have unsaved changes. Apply before closing?",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
                QMessageBox.Cancel)
            if reply == QMessageBox.Yes:
                if self._apply_changes():
                    event.accept()
                else:
                    event.ignore()
            elif reply == QMessageBox.No:
                event.accept()
            else:
                event.ignore()
        else:
            event.accept()

    # --------------------------------------------------------  Misc helpers --

    def _update_count_label(self):
        total = len(self.domains)
        if self._current_idx is not None and self._current_idx < total:
            d = self.domains[self._current_idx]
            if d.get('domain_type') == 'Range':
                info = f"Range: {d.get('min_value', '?')} \u2013 {d.get('max_value', '?')}"
            else:
                info = f"{len(d.get('coded_values', []))} coded values"
            self.count_lbl.setText(
                f"Total domains: {total}   |   "
                f"Selected: {d['name']}  ({info})")
        else:
            self.count_lbl.setText(f"Total domains: {total}")

    @staticmethod
    def _set_combo(combo, value):
        idx = combo.findText(value, Qt.MatchFixedString)
        if idx >= 0:
            combo.setCurrentIndex(idx)
        else:
            combo.addItem(value)
            combo.setCurrentText(value)

    @staticmethod
    def _decorate_domains(domains):
        decorated = []
        for d in domains:
            entry = copy.deepcopy(d)
            entry['_original_name'] = d.get('name')
            decorated.append(entry)
        return decorated

    def _is_duplicate_name(self, name, ignore_idx=None):
        wanted = name.strip().lower()
        for idx, domain in enumerate(self.domains):
            if ignore_idx is not None and idx == ignore_idx:
                continue
            if domain['name'].strip().lower() == wanted:
                return True
        return False

    def _validated_domains(self):
        cleaned = []
        seen = {}
        for idx, domain in enumerate(self.domains):
            name = domain.get('name', '').strip()
            if not name:
                QMessageBox.warning(
                    self, "Invalid Domain Name",
                    "Every domain must have a name before it can be applied.")
                return None

            key = name.lower()
            if key in seen:
                QMessageBox.warning(
                    self, "Duplicate Domain Name",
                    f"'{name}' is duplicated in the domain list.\n"
                    "Each domain name must be unique.")
                return None

            cleaned_domain = copy.deepcopy(domain)
            cleaned_domain['name'] = name
            cleaned_domain['description'] = (
                cleaned_domain.get('description', '') or '').strip()
            cleaned_domain['field_type'] = (
                cleaned_domain.get('field_type', 'String') or 'String')
            cleaned_domain['domain_type'] = (
                cleaned_domain.get('domain_type', 'CodedValue') or 'CodedValue')
            cleaned_domain['split'] = (
                cleaned_domain.get('split', 'DefaultValue') or 'DefaultValue')
            cleaned_domain['merge'] = (
                cleaned_domain.get('merge', 'DefaultValue') or 'DefaultValue')

            if cleaned_domain['domain_type'] == 'Range':
                cleaned_domain['coded_values'] = []
                cleaned_domain['min_value'] = (
                    cleaned_domain.get('min_value') or None)
                cleaned_domain['max_value'] = (
                    cleaned_domain.get('max_value') or None)
            else:
                values = []
                seen_codes = set()
                for cv in cleaned_domain.get('coded_values', []):
                    code = str(cv.get('code', '')).strip()
                    desc = str(cv.get('description', '') or '').strip()
                    if code == '':
                        continue
                    if code in seen_codes:
                        QMessageBox.warning(
                            self, "Duplicate Code",
                            f"Domain '{name}' contains the code '{code}' more than once.")
                        return None
                    seen_codes.add(code)
                    values.append({'code': code, 'description': desc})
                cleaned_domain['coded_values'] = values
                cleaned_domain['min_value'] = None
                cleaned_domain['max_value'] = None

            cleaned.append(cleaned_domain)
            seen[key] = idx

        return cleaned

    @staticmethod
    def _table_style():
        return (
            "QTableWidget { font-size:12px; }"
            "QTableWidget::item:selected { background:#378ADD; color:white; }"
            "QHeaderView::section { background:#e8eef5; padding:4px; "
            "  border:none; border-bottom:1px solid #b0c4d8; font-weight:bold; }"
        )

    @staticmethod
    def _group_style():
        return (
            "QGroupBox { font-weight:bold; color:#1a3a5c; border:1px solid #b0c4d8; "
            "border-radius:4px; margin-top:8px; padding-top:8px; }"
            "QGroupBox::title { subcontrol-origin:margin; left:10px; padding:0 4px; }"
        )

    @staticmethod
    def _primary_btn_style(bg, hover):
        return (
            f"QPushButton {{ background:{bg}; color:white; border-radius:4px; "
            f"padding:5px 20px; font-weight:bold; }}"
            f"QPushButton:hover {{ background:{hover}; }}"
        )

    @staticmethod
    def _small_btn_style():
        return (
            "QPushButton { background:#e8eef5; color:#1a3a5c; border:1px solid #b0c4d8; "
            "border-radius:3px; padding:3px 10px; font-size:11px; }"
            "QPushButton:hover { background:#c8d8ec; }"
        )
