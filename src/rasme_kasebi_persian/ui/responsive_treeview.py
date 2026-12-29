"""Responsive Treeview sizing and full-value hover access (Tk/Python 3.8)."""
import tkinter as tk


def make_treeview_responsive(tree, preferred_widths, min_width=54, anchors=None,
                             fill_column=None, visible_columns=None, hide_overflow=True,
                             minimum_widths=None):
    """Fit visible table columns to the viewport without discarding row data.

    If the viewport cannot fit all columns at a readable minimum width, only a
    presentation subset is shown. ``tree['columns']`` and the stored row values
    are never changed, so detail forms, reports and exports retain every field.
    Long visible values remain available through a hover tooltip. Optional
    per-column minimum widths keep specifically requested headings readable;
    other columns are compressed or hidden first when the viewport is narrow.
    """
    all_columns = tuple(tree.cget("columns"))
    if visible_columns is None:
        raw_display = tree.cget("displaycolumns")
        if isinstance(raw_display, str):
            try:
                display_columns = tuple(tree.tk.splitlist(raw_display))
            except Exception:
                display_columns = ()
        else:
            display_columns = tuple(raw_display or ())
        if not display_columns or display_columns == ("#all",):
            base_columns = all_columns
        else:
            base_columns = tuple(key for key in display_columns if key in all_columns)
    else:
        base_columns = tuple(key for key in visible_columns if key in all_columns)
    if not base_columns:
        base_columns = all_columns
    preferred = {key: max(min_width, int((preferred_widths or {}).get(key, 100)))
                 for key in base_columns}
    minimum_widths = {
        key: max(min_width, int(value))
        for key, value in (minimum_widths or {}).items() if key in base_columns
    }
    protected_columns = set(minimum_widths)
    anchors = anchors or {}
    state = {"active_columns": base_columns, "tooltip_window": None, "tooltip_label": None, "tooltip_text": None}

    def _priority(column, index):
        key = str(column or "").lower()
        score = 0
        if any(term in key for term in (
                "hash", "payload", "metadata", "phone", "mobile", "email", "address",
                "internal", "source_id", "note",
                "attachment", "description", "details", "secondary", "comment")):
            score -= 45
        if any(term in key for term in (
                "document_no", "invoice_no", "waybill", "barcode", "party", "owner",
                "customer", "supplier", "product", "item", "name", "date", "status",
                "amount", "balance", "price", "quantity", "qty", "total", "code",
                "title", "mark", "type", "weight", "count", "created_at", "updated_at",
                "registered_at", "created_by", "registered_by", "timestamp", "datetime",
                "actor", "operator", "author", "time", "user_id", "action", "area", "outcome")):
            score += 32
        if key in ("id", "number", "row", "sequence", "document", "reference"):
            score += 8
        score += max(0, 5 - index)
        return score

    def resize(_event=None):
        try:
            available = max(1, int(tree.winfo_width()) - 4)
            if hide_overflow:
                max_visible = max(1, available // max(min_width + 4, 58))
                if len(base_columns) > max_visible:
                    ranked = sorted(
                        enumerate(base_columns),
                        key=lambda pair: (_priority(pair[1], pair[0]), -pair[0]),
                        reverse=True,
                    )
                    selected = set(protected_columns)
                    slots = max(0, max_visible - len(selected))
                    for _index, column in ranked:
                        if slots <= 0:
                            break
                        if column in selected:
                            continue
                        selected.add(column)
                        slots -= 1
                    desired_columns = tuple(column for column in base_columns if column in selected)
                else:
                    desired_columns = base_columns
            else:
                desired_columns = base_columns
            if not desired_columns:
                desired_columns = base_columns

            effective_min_width = max(24, min(min_width, available // max(1, len(desired_columns))))

            def _widths_for(columns):
                mins = {key: max(effective_min_width, minimum_widths.get(key, effective_min_width))
                        for key in columns}
                desired_total = sum(max(preferred.get(key, 100), mins[key]) for key in columns)
                floor_total = sum(mins.values())
                usable = max(floor_total, available)
                scale = min(1.0, usable / float(desired_total or 1))
                widths = [max(mins[key], int(max(preferred.get(key, 100), mins[key]) * scale))
                          for key in columns]
                overflow = sum(widths) - available
                if overflow > 0:
                    reducible = sorted(
                        range(len(columns)),
                        key=lambda i: (columns[i] in protected_columns,
                                       widths[i] - mins[columns[i]]),
                    )
                    for index in reducible:
                        reduction = min(overflow, widths[index] - mins[columns[index]])
                        widths[index] -= reduction
                        overflow -= reduction
                        if overflow <= 0:
                            break
                return widths, mins

            widths, mins = _widths_for(desired_columns)
            # If protected headings plus the other visible fields do not fit,
            # retain the protected headings and remove lowest-priority optional
            # columns before allowing the protected titles to shrink.
            while (hide_overflow and protected_columns and sum(widths) > available
                   and len(desired_columns) > 1
                   and any(key not in protected_columns for key in desired_columns)):
                removable = [key for key in desired_columns if key not in protected_columns]
                indexed = {key: index for index, key in enumerate(base_columns)}
                remove_key = min(removable, key=lambda key: _priority(key, indexed.get(key, 99)))
                desired_columns = tuple(key for key in desired_columns if key != remove_key)
                widths, mins = _widths_for(desired_columns)

            state["active_columns"] = desired_columns
            try:
                raw_current = tree.cget("displaycolumns")
                if isinstance(raw_current, str):
                    current_display = tuple(tree.tk.splitlist(raw_current))
                else:
                    current_display = tuple(raw_current or ())
                if current_display != desired_columns:
                    tree.configure(displaycolumns=desired_columns)
            except Exception:
                pass

            if fill_column in desired_columns:
                spare = max(0, available - sum(widths))
                if spare:
                    widths[desired_columns.index(fill_column)] += spare
            for key, width in zip(desired_columns, widths):
                tree.column(key, width=width, minwidth=mins.get(key, effective_min_width),
                            stretch=(fill_column not in desired_columns),
                            anchor=anchors.get(key, "e"))
        except Exception:
            pass

    def hide_tooltip(_event=None):
        win = state.get("tooltip_window")
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass
        state.update(tooltip_window=None, tooltip_label=None, tooltip_text=None)

    def show_full_value(event):
        try:
            row_id = tree.identify_row(event.y)
            col_id = tree.identify_column(event.x)
            if not row_id or not col_id:
                hide_tooltip()
                return
            visual_index = int(col_id[1:]) - 1
            raw_display = tree.cget("displaycolumns")
            if isinstance(raw_display, str):
                display_columns = tuple(tree.tk.splitlist(raw_display))
            else:
                display_columns = tuple(raw_display or ())
            if not display_columns or display_columns == ("#all",):
                visual_columns = state["active_columns"]
            else:
                visual_columns = display_columns
            if visual_index < 0 or visual_index >= len(visual_columns):
                hide_tooltip()
                return
            actual_column = visual_columns[visual_index]
            try:
                value_index = all_columns.index(actual_column)
            except ValueError:
                hide_tooltip()
                return
            values = tree.item(row_id, "values")
            if value_index < 0 or value_index >= len(values):
                hide_tooltip()
                return
            value = str(values[value_index] if values[value_index] is not None else "")
            if not value or len(value) < 14:
                hide_tooltip()
                return
            if state.get("tooltip_text") == value and state.get("tooltip_window") is not None:
                return
            hide_tooltip()
            win = tk.Toplevel(tree)
            win.wm_overrideredirect(True)
            win._rasme_skip_global_geometry = True
            label = tk.Label(win, text=value, justify="right", anchor="e",
                             bg="#FFF9DB", fg="#202020", relief="solid",
                             borderwidth=1, padx=7, pady=4, wraplength=560)
            label.pack()
            x = tree.winfo_rootx() + min(max(8, event.x + 14), max(8, tree.winfo_width() - 80))
            y = tree.winfo_rooty() + event.y + 20
            win.geometry("+{}+{}".format(x, y))
            state.update(tooltip_window=win, tooltip_label=label, tooltip_text=value)
        except Exception:
            hide_tooltip()

    tree.bind("<Configure>", resize, add="+")
    tree.bind("<Motion>", show_full_value, add="+")
    tree.bind("<Leave>", hide_tooltip, add="+")
    tree.after_idle(resize)
    try:
        tree._rasme_responsive_width_handler = resize
        tree._rasme_responsive_tree_base_columns = base_columns
    except Exception:
        pass
    return resize
