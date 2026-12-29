"""Simple, consistent workflow for consignment returns."""
import os
import tempfile
import uuid
import zipfile
import tkinter as tk
from tkinter import ttk, messagebox, simpledialog, filedialog
from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

from rasme_kasebi_persian.core.jalali import format_jalali
from rasme_kasebi_persian.ui.date_field import attach_jalali_calendar
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, build_kodkhoda_button, build_kodkhoda_header,
    configure_kodkhoda_treeview, configure_kodkhoda_tree_rows,
    insert_kodkhoda_row, configure_rtl_combobox, build_rtl_field_caption,
    build_rtl_caption_button,
)
from rasme_kasebi_persian.ui.attachments_dialog import (
    open_attachment_manager, attachment_counts_for_rows, attachment_indicator,
)
from rasme_kasebi_persian.ui.local_printing import open_local_html_file, append_attachment_count_note
from rasme_kasebi_persian.application.consignment_return_printing import render_consignment_return_html
from rasme_shared_core.persian_text import to_persian_digits, to_standard_digits, bind_persian_input
from rasme_shared_core.sales import format_cargo_mark_display, format_public_cargo_mark_display
from rasme_kasebi_persian.ui.localized_excel import write_xlsx
from rasme_shared_core.persian_text import rtl_widget_text
from rasme_kasebi_persian.ui.persian_input import bind_persian_numeric_input
from rasme_kasebi_persian.ui.localized_dialogs import ask_yes_no
from rasme_kasebi_persian.ui.status_highlights import lifecycle_status_tag, configure_lifecycle_status_tags
from rasme_kasebi_persian.ui.responsive_treeview import make_treeview_responsive


def _format_return_weight_kg(value):
    """Format kilograms with a maximum of three fractional digits."""
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            return "—"
        rounded = number.quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)
        rendered = format(rounded.normalize(), "f")
        return to_persian_digits("0" if rendered == "-0" else rendered)
    except (InvalidOperation, TypeError, ValueError):
        return "—"


def _validate_return_weight_kg(value, product_name=""):
    """Parse an optional positive kg value and limit precision to 0.001 kg."""
    raw = to_standard_digits(str(value or "")).replace(",", "").replace("٬", "").replace("٫", ".").strip()
    if not raw:
        return ""
    try:
        number = Decimal(raw)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("وزن کل عودت کالای «{}» باید عددی بزرگ‌تر از صفر و برحسب کیلوگرم باشد.".format(product_name))
    if not number.is_finite() or number <= 0:
        raise ValueError("وزن کل عودت کالای «{}» باید عددی بزرگ‌تر از صفر و برحسب کیلوگرم باشد.".format(product_name))
    if number.normalize().as_tuple().exponent < -3:
        raise ValueError("وزن کل عودت کالای «{}» حداکثر می‌تواند سه رقم اعشار داشته باشد (دقت یک گرم).".format(product_name))
    return format(number.normalize(), "f")


def _returnable_stock_weight_kg(line, catalog_service=None):
    """Calculate the kg equivalent of returnable stock from recorded measurements.

    The measured net weight of the original consignment line is preferred.
    For mass base units without a recorded net weight, use the configured unit
    conversion factor. Unknown count/volume units are never assigned a guessed
    weight.
    """
    try:
        delivered = Decimal(str(line.get("delivered_quantity") or "0"))
        base_quantity = Decimal(str(line.get("base_quantity") or "0"))
        returnable_quantity = Decimal(str(line.get("remaining_returnable_quantity") or "0"))
        if delivered <= 0 or base_quantity <= 0 or returnable_quantity <= 0:
            return None

        original_net = line.get("net_weight_kg")
        if original_net not in (None, ""):
            try:
                net_weight = Decimal(str(original_net))
            except (InvalidOperation, TypeError, ValueError):
                net_weight = None
            if net_weight is not None and net_weight.is_finite() and net_weight > 0:
                return net_weight * returnable_quantity / delivered

        if line.get("base_unit_dimension_snapshot") != "وزن":
            return None

        base_unit = None
        getter = getattr(catalog_service, "get_unit", None)
        if callable(getter) and line.get("base_unit_id"):
            try:
                base_unit = getter(line.get("base_unit_id")) or None
            except Exception:
                base_unit = None
        unit = dict(base_unit or {})
        if not unit:
            unit["name"] = str(line.get("base_unit_name_snapshot") or "").strip()

        configured_factor = unit.get("weight_to_kg_factor")
        if configured_factor not in (None, ""):
            factor = Decimal(to_standard_digits(str(configured_factor)).replace("٫", "."))
        else:
            name = str(unit.get("name") or "").replace(" ", "")
            symbol = str(unit.get("symbol") or "").replace(" ", "")
            known_factors = {
                "گرم": Decimal("0.001"), "g": Decimal("0.001"),
                "کیلوگرم": Decimal("1"), "کیلو": Decimal("1"), "kg": Decimal("1"),
                "تن": Decimal("1000"), "t": Decimal("1000"),
            }
            factor = known_factors.get(name) or known_factors.get(symbol)
        if factor is None or not factor.is_finite() or factor <= 0:
            return None
        return (returnable_quantity * base_quantity / delivered) * factor
    except (InvalidOperation, TypeError, ValueError, ZeroDivisionError):
        return None


class ConsignmentReturnFrame(object):
    """A compact register. Drafts may be edited/deleted; confirmed returns are reversible, not erased."""

    def __init__(self,parent,service,actor_user_id,permissions,font_family,theme_name,catalog_service=None):
        self.parent=parent
        self.service=service
        self.catalog_service=catalog_service
        self.actor=str(actor_user_id or "")
        self.permissions=set(permissions or ())
        self.font=font_family
        self.theme=theme_name
        self.colors=theme_colors(theme_name)
        self.attachments=getattr(parent.winfo_toplevel(),"_rasme_attachment_service",None)
        self.frame=tk.Frame(parent,bg=self.colors["background"])
        self.frame.pack(fill="both",expand=True)
        self.rows={}
        build_kodkhoda_header(self.frame,"عودت بار به صاحب محموله",self.font,self.theme)
        toolbar=tk.Frame(self.frame,bg=self.colors["background"])
        toolbar.pack(fill="x",padx=8,pady=(4,6))
        self._button(toolbar,"ثبت عودت جدید",self.open_dialog,primary=True).pack(side="right",padx=2)
        self._button(toolbar,"ویرایش پیش‌نویس",self.edit_selected).pack(side="right",padx=2)
        self._button(toolbar,"قطعی‌سازی",self.confirm_selected,primary=True).pack(side="right",padx=2)
        self._button(toolbar,"حذف پیش‌نویس",self.delete_selected,danger=True).pack(side="right",padx=2)
        self._button(toolbar,"ابطال عودت قطعی",self.cancel_selected,danger=True).pack(side="right",padx=2)
        if "users.manage_permissions" in self.permissions:
            self._button(toolbar,"بازیابی سند",self.recover_selected,primary=True).pack(side="right",padx=2)
        self._button(toolbar,"چاپ / ذخیره PDF",self.print_selected).pack(side="left",padx=2)
        self._button(toolbar,"Excel",self.export_selected_excel).pack(side="left",padx=2)
        self._button(toolbar,"فایل‌های ضمیمه",self.attach_selected).pack(side="left",padx=2)
        self._button(toolbar,"به‌روزرسانی",self.refresh).pack(side="left",padx=2)
        host=tk.Frame(self.frame,bg=self.colors["background"])
        host.pack(fill="both",expand=True,padx=8,pady=4)
        host.grid_rowconfigure(0,weight=1);host.grid_columnconfigure(0,weight=1)
        self.columns=("status","date","owner","cargo","weight","source","number","attachments")
        style,_=configure_kodkhoda_treeview(self.frame,self.font,self.theme,style_prefix="ConsignmentReturn")
        self.tree=ttk.Treeview(host,columns=self.columns,show="headings",style=style,selectmode="browse",height=16)
        configure_kodkhoda_tree_rows(self.tree,self.theme)
        configure_lifecycle_status_tags(self.tree)
        heads={"status":"وضعیت سند","date":"تاریخ و ساعت","owner":"صاحب بار",
               "cargo":"اقلام و مقدار عودت","source":"محموله اصلی","number":"شماره عودت",
               "weight":"وزن کل عودت (کیلوگرم)","attachments":"مدارک مستند"}
        widths={"status":95,"date":145,"owner":165,"cargo":320,"weight":145,"source":140,"number":130,"attachments":105}
        for col in self.columns:
            self.tree.heading(col,text=heads[col],anchor="e")
            self.tree.column(col,width=widths[col],minwidth=65,anchor="e",stretch=col in ("cargo","owner"))
        ys=ttk.Scrollbar(host,orient="vertical",command=self.tree.yview)
        xs=ttk.Scrollbar(host,orient="horizontal",command=self.tree.xview)
        self.tree.configure(yscrollcommand=ys.set,xscrollcommand=xs.set)
        self.tree.grid(row=0,column=0,sticky="nsew");ys.grid(row=0,column=1,sticky="ns");xs.grid(row=1,column=0,sticky="ew")
        # The rightmost RTL column is the return number. Let this real column
        # consume spare viewport width instead of leaving an unlabeled white
        # strip beside it; keep all columns available through horizontal scroll.
        make_treeview_responsive(
            self.tree, widths, min_width=58, fill_column="number",
            visible_columns=self.columns, hide_overflow=False, anchors={"number": "e"},
        )
        self.tree.bind("<Double-1>",lambda _e:self.print_selected())
        self.status_var=tk.StringVar(value="")
        tk.Label(self.frame,textvariable=self.status_var,bg=self.colors["background"],fg=self.colors["muted"],
                 font=(self.font,8),anchor="e").pack(fill="x",padx=10,pady=(2,4))
        self.refresh()

    def _button(self,parent,title,callback,primary=False,danger=False):
        c=self.colors
        return tk.Button(parent,text=title,command=callback,font=(self.font,8,"bold"),
            bg=c["danger"] if danger else (c["accent"] if primary else c["surface"]),
            fg="#FFFFFF" if primary or danger else c["text"],activebackground=c["navy"],
            activeforeground="#FFFFFF",relief="flat" if primary or danger else "solid",
            bd=0 if primary or danger else 1,padx=9,pady=4,cursor="hand2")

    def refresh(self):
        self.tree.delete(*self.tree.get_children())
        self.rows={}
        try:
            docs=self.service.list_returns()
        except Exception as exc:
            messagebox.showerror("فهرست عودت‌ها",str(exc),parent=self.frame)
            return
        attachment_counts=attachment_counts_for_rows(self.attachments,"consignment_return",docs)
        for doc in docs:
            iid=str(doc["id"]);self.rows[iid]=doc
            parts=[]
            weight_total=Decimal("0")
            has_weight=False
            for line in doc.get("lines",[]):
                parts.append("{}: {} {}".format(line["product_name_snapshot"],
                    to_persian_digits(line["returned_delivery_quantity"]),line["delivery_unit_name_snapshot"]))
                if line.get("net_weight_kg") not in (None, ""):
                    weight_total += Decimal(str(line["net_weight_kg"]))
                    has_weight=True
            date_text=to_persian_digits((doc.get("jalali_date") or "")+" "+(doc.get("return_time") or ""))
            weight_text=(to_persian_digits(format(weight_total.normalize(),"f"))+" کیلوگرم") if has_weight else "—"
            values=(doc.get("status",""),date_text,doc.get("owner_name_snapshot",""),"؛ ".join(parts),weight_text,
                    to_persian_digits(doc.get("consignment_document_no","")),to_persian_digits(doc.get("document_no","")),
                    attachment_indicator(attachment_counts.get(iid,0)))
            status_tag=lifecycle_status_tag(doc.get("status"))
            tags=(status_tag,) if status_tag else ()
            insert_kodkhoda_row(self.tree,"","end",iid=iid,values=values,tags=tags)
        attention=sum(1 for doc in docs if doc.get("status") in ("در حال ثبت","در حال جبران","در حال ابطال","نیازمند رسیدگی"))
        status_text="تعداد اسناد عودت: {}".format(to_persian_digits(len(docs)))
        if attention:
            status_text += " | اسناد نیازمند بازیابی: {}".format(to_persian_digits(attention))
            if "users.manage_permissions" not in self.permissions:
                status_text += " | برای رسیدگی به مدیر سیستم اطلاع دهید"
        self.status_var.set(status_text)

    def _selected(self):
        selected=self.tree.selection()
        if not selected:
            messagebox.showinfo("انتخاب سند","ابتدا سند عودت موردنظر را انتخاب کنید.",parent=self.frame)
            return None
        return self.rows.get(selected[0])

    def open_dialog(self,existing=None):
        docs=[row for row in self.service.list(status="تأییدشده") if row.get("status")=="تأییدشده"]
        if existing:
            source_id=existing["consignment_id"]
            source_doc=self.service.get(source_id)
            if source_doc and source_doc not in docs:
                docs.append(source_doc)
        if not docs:
            messagebox.showinfo("ثبت عودت","هنوز محموله تأییدشده‌ای برای عودت پیدا نشد.",parent=self.frame)
            return
        labels={"{} | {}".format(to_persian_digits(x["document_no"]),x["owner_name_snapshot"]):x["id"] for x in docs}
        top=tk.Toplevel(self.frame)
        top.title("ویرایش پیش‌نویس عودت" if existing else "ثبت عودت بار")
        top.configure(bg=self.colors["background"])
        sw=max(800,int(top.winfo_screenwidth()));sh=max(600,int(top.winfo_screenheight()))
        width=min(1020,sw-80);height=min(690,sh-100)
        top.geometry("{}x{}+{}+{}".format(width,height,max(10,(sw-width)//2),max(10,(sh-height)//2)))
        top.minsize(min(760,width),min(540,height));top.transient(self.frame.winfo_toplevel());top.grab_set()
        build_kodkhoda_header(top,"اطلاعات عودت بار",self.font,self.theme,height=42)

        meta=tk.Frame(top,bg=self.colors["background"]);meta.pack(fill="x",padx=12,pady=5)
        date_var=tk.StringVar(value=to_persian_digits((existing or {}).get("jalali_date") or format_jalali(date.today(),persian_digits=True)))
        time_var=tk.StringVar(value=to_persian_digits((existing or {}).get("return_time") or datetime.now().strftime("%H:%M")))
        source_var=tk.StringVar(value=next((label for label,ident in labels.items() if ident==((existing or {}).get("consignment_id") or "")),next(iter(labels))))
        self._field(meta,"محموله",ttk.Combobox(meta,textvariable=source_var,values=list(labels),state="readonly",
            justify="right",font=(self.font,9)),0,0,2)
        date_entry=ttk.Entry(meta,textvariable=date_var,justify="right",font=(self.font,9))
        attach_jalali_calendar(date_entry,self.font,self.theme)
        self._field(meta,"تاریخ شمسی",date_entry,0,2,1)
        self._field(meta,"ساعت",ttk.Entry(meta,textvariable=time_var,justify="center",font=(self.font,9),width=9),0,3,1)
        source_widget=meta.grid_slaves(row=0,column=1)[0]
        configure_rtl_combobox(source_widget,self.font,9,self.theme,self.colors)
        if existing:
            source_widget.configure(state="disabled")
        for child in meta.winfo_children():
            if isinstance(child,ttk.Entry):bind_persian_input(child,live=False)

        scroll_host=tk.Frame(top,bg=self.colors["background"]);scroll_host.pack(fill="both",expand=True,padx=12,pady=4)
        canvas=tk.Canvas(scroll_host,bg=self.colors["background"],highlightthickness=0)
        scroll=ttk.Scrollbar(scroll_host,orient="vertical",command=canvas.yview)
        canvas.configure(yscrollcommand=scroll.set)
        canvas.pack(side="left",fill="both",expand=True);scroll.pack(side="right",fill="y")
        inner=tk.Frame(canvas,bg=self.colors["background"]);window_id=canvas.create_window((0,0),window=inner,anchor="nw")
        inner.bind("<Configure>",lambda _e:canvas.configure(scrollregion=canvas.bbox("all")))
        canvas.bind("<Configure>",lambda e:canvas.itemconfigure(window_id,width=e.width))

        notes_var=tk.StringVar(value=(existing or {}).get("notes", ""))
        notes_frame=tk.Frame(top,bg=self.colors["background"]);notes_frame.pack(fill="x",padx=12,pady=(2,4))
        tk.Label(notes_frame,text="توضیحات کلی، اختیاری",bg=self.colors["background"],fg=self.colors["text"],
                 font=(self.font,8,"bold"),anchor="e").pack(fill="x")
        notes_entry=ttk.Entry(notes_frame,textvariable=notes_var,justify="right",font=(self.font,9))
        notes_entry.pack(fill="x",pady=(1,0));bind_persian_input(notes_entry,live=False)

        line_widgets={}
        weight_vars=[]
        weight_summary_var=tk.StringVar(master=top,value="جمع وزن عودت: —")
        def update_weight_summary(*_):
            total=Decimal("0")
            count=0
            for variable in list(weight_vars):
                raw=to_standard_digits(variable.get()).replace(",","").replace("٬","").replace("٫",".").strip()
                if not raw:
                    continue
                try:
                    value=Decimal(raw)
                    if value.is_finite() and value > 0:
                        total += value
                        count += 1
                except Exception:
                    continue
            text=(to_persian_digits(format(total.normalize(),"f"))+" کیلوگرم") if count else "—"
            weight_summary_var.set("جمع وزن‌های واردشده: {}".format(text))

        old_by_line={x["consignment_line_id"]:x for x in (existing or {}).get("lines",[])}
        def fill_lines(*_):
            for child in inner.winfo_children():child.destroy()
            line_widgets.clear()
            weight_vars[:] = []
            selected_id=labels.get(source_var.get())
            returnable=self.service.get_returnable_lines(selected_id)
            if not returnable:
                tk.Label(inner,text="برای این محموله در حال حاضر قلم قابل عودتی پیدا نشد.",
                    bg=self.colors["background"],fg=self.colors["muted"],font=(self.font,9),anchor="e").pack(fill="x",pady=16)
                return
            for index,line in enumerate(returnable):
                previous=old_by_line.get(line["id"],{})
                card=tk.Frame(inner,bg=self.colors["surface"],bd=1,relief="solid")
                card.pack(fill="x",padx=3,pady=4)
                tk.Label(card,text="{}{}".format(line["product_name_snapshot"],
                    (" | علامت بار: "+(format_public_cargo_mark_display(line.get("cargo_mark","")))) if line.get("cargo_mark") else ""),
                    bg=self.colors["surface"],fg=self.colors["navy"],font=(self.font,9,"bold"),anchor="e").pack(fill="x",padx=8,pady=(5,1))
                stock_weight = _returnable_stock_weight_kg(line, self.catalog_service)
                weight_text = (
                    "معادل وزنی موجودی قابل عودت: {} کیلوگرم".format(_format_return_weight_kg(stock_weight))
                    if stock_weight is not None else "معادل وزنی موجودی قابل عودت: اطلاعات وزن ثبت نشده"
                )
                tk.Label(card,text="مقدار قابل عودت: {} {}  |  {}".format(
                    to_persian_digits(line["remaining_returnable_quantity"]),
                    line["delivery_unit_name_snapshot"], weight_text),bg=self.colors["surface"],fg=self.colors["muted"],
                    font=(self.font,8),anchor="e").pack(fill="x",padx=8,pady=(0,3))
                fields=tk.Frame(card,bg=self.colors["surface"]);fields.pack(fill="x",padx=6,pady=3)
                qty=tk.StringVar(value=to_persian_digits(previous.get("returned_delivery_quantity","")))
                ptype=tk.StringVar(value=previous.get("package_type_snapshot") or line["delivery_unit_name_snapshot"])
                pcount=tk.StringVar(value=to_persian_digits(previous.get("package_count", "")))
                weight=tk.StringVar(value=to_persian_digits(previous.get("net_weight_kg", "")))
                reason=tk.StringVar(value=previous.get("reason", ""))
                qty_entry=ttk.Entry(fields,textvariable=qty,justify="right",font=(self.font,9),width=14)
                ptype_entry=ttk.Entry(fields,textvariable=ptype,justify="right",font=(self.font,9),width=17)
                pcount_entry=ttk.Entry(fields,textvariable=pcount,justify="right",font=(self.font,9),width=12)
                weight_entry=ttk.Entry(fields,textvariable=weight,justify="right",font=(self.font,9),width=14)
                reason_entry=ttk.Entry(fields,textvariable=reason,justify="right",font=(self.font,9))
                self._field(fields,"مقدار عودت",qty_entry,0,0,1)
                self._field(fields,"نوع بسته‌بندی",ptype_entry,0,1,1)
                self._field(fields,"تعداد بسته",pcount_entry,0,2,1)
                self._field(fields,"وزن کل بار عودت (کیلوگرم)",weight_entry,1,0,2)
                self._field(fields,"علت عودت (الزامی)",reason_entry,1,2,2)
                for widget in (qty_entry, ptype_entry, pcount_entry, weight_entry, reason_entry):
                    bind_persian_input(widget,live=False)
                # Quantities, package counts and returned weights are numeric-only;
                # convert Latin digits immediately while typing or pasting.
                for widget in (qty_entry, pcount_entry, weight_entry):
                    bind_persian_numeric_input(widget)
                weight.trace_add("write", update_weight_summary)
                weight_vars.append(weight)
                line_widgets[line["id"]]=(line,qty,ptype,pcount,weight,reason)
            update_weight_summary()
        source_widget.bind("<<ComboboxSelected>>",fill_lines)
        fill_lines()

        def make_payload():
            payload=[]
            for line_id,(line,qty_var,ptype_var,count_var,weight_var,reason_var) in line_widgets.items():
                raw=to_standard_digits(qty_var.get()).replace(",","").replace("٬","").replace("٫",".").strip()
                if not raw:continue
                try:
                    if Decimal(raw)>Decimal(line["remaining_returnable_quantity"]):
                        raise ValueError("مقدار عودت کالای «{}» بیش از مقدار قابل عودت است.".format(line["product_name_snapshot"]))
                except Exception as exc:
                    if isinstance(exc,ValueError):raise
                    raise ValueError("مقدار عودت کالای «{}» معتبر نیست.".format(line["product_name_snapshot"]))
                reason=reason_var.get().strip()
                if len(reason)<3:raise ValueError("برای کالای «{}» علت عودت را وارد کنید.".format(line["product_name_snapshot"]))
                weight_raw=_validate_return_weight_kg(weight_var.get(), line["product_name_snapshot"])
                payload.append({"consignment_line_id":line_id,"returned_quantity":raw,
                    "package_type":ptype_var.get().strip() or line["delivery_unit_name_snapshot"],
                    "package_count":count_var.get().strip() or raw,
                    "returned_total_weight_kg":weight_raw,"reason":reason})
            if not payload:raise ValueError("مقدار حداقل یک قلم را وارد کنید.")
            return {"jalali_date":date_var.get(),"return_time":time_var.get(),"notes":notes_var.get(),"lines":payload}

        footer=tk.Frame(top,bg=self.colors["background"]);footer.pack(fill="x",padx=12,pady=8)
        tk.Label(footer,textvariable=weight_summary_var,bg=self.colors["background"],fg=self.colors["navy"],
                 font=(self.font,8,"bold"),anchor="e").pack(side="right",padx=8)
        pending_attachment_paths=[]
        def choose_evidence():
            if self.attachments is None:
                messagebox.showwarning("مدارک مستند","سرویس مدارک مستند در دسترس نیست.",parent=top);return
            chosen=filedialog.askopenfilenames(parent=top,title="انتخاب مدارک مستند (اختیاری)",
                filetypes=(("همهٔ فایل‌ها","*.*"),))
            if not chosen:return
            for path in chosen:
                if path not in pending_attachment_paths:pending_attachment_paths.append(path)
            evidence_count_var.set("{} فایل انتخاب شده".format(to_persian_digits(len(pending_attachment_paths))))
        def attach_evidence(document):
            failed=[]
            for path in list(pending_attachment_paths):
                try:
                    self.attachments.add_file("consignment_return",document["id"],path,self.actor)
                    pending_attachment_paths.remove(path)
                except Exception:failed.append(path)
            evidence_count_var.set(
                "{} فایل انتخاب شده".format(to_persian_digits(len(pending_attachment_paths)))
                if pending_attachment_paths else "")
            return failed
        evidence_button=build_rtl_caption_button(
            footer, "مدارک مستند (اختیاری)", choose_evidence,
            self.font, 8, self.colors["accent"], "#FFFFFF",
            self.colors.get("navy_2", self.colors["accent"]),
            self.colors.get("navy", self.colors["accent"]),
            border=self.colors.get("border"), padx=9, pady=4,
        )
        evidence_button.pack(side="right",padx=3)
        evidence_count_var=tk.StringVar(master=footer,value="")
        tk.Label(footer,textvariable=evidence_count_var,bg=self.colors["background"],
                 fg=self.colors["muted"],font=(self.font,8),anchor="e").pack(side="right",padx=(2,5))
        def selected_id():return labels.get(source_var.get())
        def save_draft(close=True):
            try:
                payload=make_payload()
                if existing:
                    saved=self.service.update_return_draft(existing["id"],payload,self.actor)
                else:
                    saved=self.service.create_return(selected_id(),payload,self.actor,confirm=False)
                if close:
                    failed=attach_evidence(saved) if pending_attachment_paths else []
                    if failed:
                        messagebox.showwarning("ثبت عودت و مدارک","پیش‌نویس ذخیره شد، اما افزودن {} فایل کامل نشد؛ بعداً از فهرست عودت می‌توانید ضمیمه کنید.".format(
                            to_persian_digits(len(failed))),parent=top)
                    top.destroy();self.refresh()
                else:
                    messagebox.showinfo("ذخیره پیش‌نویس","پیش‌نویس عودت ذخیره شد.",parent=top)
                return saved
            except Exception as exc:
                messagebox.showerror("ذخیره عودت",str(exc),parent=top);return None
        def confirm_return():
            try:
                payload=make_payload()
                if existing:
                    self.service.update_return_draft(existing["id"],payload,self.actor)
                    result=self.service.confirm_return(existing["id"],self.actor)
                else:
                    result=self.service.create_return(selected_id(),payload,self.actor,confirm=True)
                failed=attach_evidence(result) if pending_attachment_paths else []
                messagebox.showinfo("ثبت عودت","سند عودت {} قطعی شد و گردش موجودی ثبت شد.".format(
                    to_persian_digits(result["document_no"])),parent=top)
                if failed:
                    messagebox.showwarning("مدارک مستند","سند قطعی شد، اما افزودن {} فایل کامل نشد؛ از فهرست عودت دوباره ضمیمه کنید.".format(
                        to_persian_digits(len(failed))),parent=top)
                top.destroy();self.refresh()
            except Exception as exc:
                messagebox.showerror("ثبت عودت",str(exc),parent=top)
                if getattr(exc,"return_id",None):
                    # The numbered document remains visible with its true
                    # lifecycle state (draft/recovery); avoid an unnoticed
                    # duplicate on a second click.
                    top.destroy()
                    self.refresh()
        self._button(footer,"ذخیره پیش‌نویس",save_draft).pack(side="right",padx=3)
        self._button(footer,"ثبت قطعی عودت",confirm_return,primary=True).pack(side="right",padx=3)
        self._button(footer,"انصراف",top.destroy).pack(side="left",padx=3)

    def _field(self,parent,label,widget,row,column,span=1):
        parent.grid_columnconfigure(column*2+1,weight=1)
        build_rtl_field_caption(parent,label,self.font,8,parent.cget("bg"),self.colors["text"],bold=True).grid(
            row=row,column=column*2,sticky="e",padx=(6,2),pady=3)
        widget.grid(row=row,column=column*2+1,columnspan=span*2-1,sticky="ew",padx=(2,6),pady=3,ipady=3)

    def edit_selected(self):
        doc=self._selected()
        if not doc:return
        if doc.get("status")!="پیش‌نویس":
            messagebox.showinfo("ویرایش عودت","سند قطعی قابل ویرایش مستقیم نیست. برای اصلاح آن، ابتدا از گزینه «ابطال عودت قطعی» استفاده کنید و سپس سند صحیح را ثبت کنید.",parent=self.frame)
            return
        self.open_dialog(existing=self.service.get_return(doc["id"]))

    def confirm_selected(self):
        doc=self._selected()
        if not doc:return
        if doc.get("status")!="پیش‌نویس":
            messagebox.showinfo("قطعی‌سازی عودت","فقط پیش‌نویس قابل قطعی‌سازی است.",parent=self.frame);return
        if not ask_yes_no("قطعی‌سازی عودت","پس از قطعی‌سازی، مقدار عودت از موجودی کم می‌شود. ادامه می‌دهید؟",parent=self.frame):return
        try:
            result=self.service.confirm_return(doc["id"],self.actor)
            messagebox.showinfo("قطعی‌سازی عودت","سند {} قطعی شد.".format(to_persian_digits(result["document_no"])),parent=self.frame)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("قطعی‌سازی عودت",str(exc),parent=self.frame)
            self.refresh()

    def delete_selected(self):
        doc=self._selected()
        if not doc:return
        if doc.get("status")!="پیش‌نویس":
            messagebox.showwarning("حذف عودت","سند قطعی حذف فیزیکی نمی‌شود؛ از گزینه ابطال استفاده کنید.",parent=self.frame);return
        if not ask_yes_no("حذف پیش‌نویس","پیش‌نویس انتخاب‌شده حذف شود؟",parent=self.frame):return
        try:
            self.service.delete_return_draft(doc["id"],self.actor,"حذف توسط کاربر")
            if self.attachments is not None:
                self.attachments.delete_for_document("consignment_return",doc["id"],self.actor)
            messagebox.showinfo("حذف پیش‌نویس","پیش‌نویس حذف شد.",parent=self.frame);self.refresh()
        except Exception as exc:messagebox.showerror("حذف پیش‌نویس",str(exc),parent=self.frame)

    def cancel_selected(self):
        doc=self._selected()
        if not doc:return
        if doc.get("status")!="تأییدشده":
            messagebox.showinfo("ابطال عودت","فقط سند قطعی و فعال قابل ابطال است.",parent=self.frame);return
        reason=simpledialog.askstring("ابطال عودت قطعی","علت ابطال را وارد کنید",parent=self.frame)
        if reason is None:return
        try:
            result=self.service.cancel_return(doc["id"],self.actor,reason)
            messagebox.showinfo("ابطال عودت","سند {} ابطال شد؛ سابقه سند و گردش اصلاحی موجودی حفظ شده است.".format(
                to_persian_digits(result["document_no"])),parent=self.frame)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("ابطال عودت",str(exc),parent=self.frame)
            self.refresh()

    def recover_selected(self):
        if "users.manage_permissions" not in self.permissions:
            messagebox.showwarning("بازیابی سند","این عملیات فقط برای مدیر دارای دسترسی مدیریت کاربران و مجوزها مجاز است.",parent=self.frame)
            return
        doc=self._selected()
        if not doc:return
        if doc.get("status") not in ("در حال ثبت","در حال جبران","در حال ابطال","نیازمند رسیدگی"):
            messagebox.showinfo("بازیابی سند","سند انتخاب‌شده نیازمند بازیابی نیست.",parent=self.frame)
            return
        if not ask_yes_no("بازیابی سند عودت",
            "نرم‌افزار گردش‌های ثبت‌شدهٔ این سند را با کلیدهای یکتا بررسی و عملیات نیمه‌تمام را تکمیل یا جبران می‌کند. ادامه می‌دهید؟",
            parent=self.frame):
            return
        try:
            result=self.service.recover_return(doc["id"],self.actor)
            messages={
                "تأییدشده":"ثبت موجودی و قطعی‌سازی سند تکمیل شد.",
                "لغوشده":"ابطال سند و بازگرداندن موجودی تکمیل شد.",
                "پیش‌نویس":"گردش ناقص جبران شد و سند به پیش‌نویس امن بازگشت؛ اکنون می‌توانید آن را بررسی و دوباره ثبت کنید.",
            }
            messagebox.showinfo("بازیابی سند",messages.get(result.get("status"),"وضعیت سند: {}".format(result.get("status"))),parent=self.frame)
            self.refresh()
        except Exception as exc:
            messagebox.showerror("بازیابی سند",str(exc),parent=self.frame)
            self.refresh()

    def _open_attachments(self,doc):
        return open_attachment_manager(self.frame,self.attachments,"consignment_return",doc.get("id"),
            self.actor,self.font,self.theme,to_persian_digits(doc.get("document_no","")),on_change=self.refresh)

    def attach_selected(self):
        doc=self._selected()
        if doc:self._open_attachments(doc)

    def export_selected_excel(self):
        doc=self._selected()
        if not doc:return
        headers=("شماره عودت","تاریخ","ساعت","صاحب بار","محموله اصلی","کالا","علامت بار",
                 "مقدار عودت","واحد تحویل","وزن خالص (کیلوگرم)","علت عودت","نوع بسته‌بندی","تعداد بسته","وضعیت")
        rows=[]
        for line in doc.get("lines",[]):
            rows.append((
                to_persian_digits(doc.get("document_no","")),
                to_persian_digits(doc.get("jalali_date","")),
                to_persian_digits(doc.get("return_time","")),
                doc.get("owner_name_snapshot",""),
                to_persian_digits(doc.get("consignment_document_no","")),
                line.get("product_name_snapshot",""),
                format_public_cargo_mark_display(line.get("cargo_mark_snapshot") or line.get("cargo_mark") or ""),
                to_persian_digits(line.get("returned_delivery_quantity","")),
                line.get("delivery_unit_name_snapshot",""),
                to_persian_digits(line.get("net_weight_kg") or ""),
                line.get("reason",""), line.get("package_type_snapshot",""),
                to_persian_digits(line.get("package_count","")), doc.get("status",""),
            ))
        path=filedialog.asksaveasfilename(parent=self.frame,title="ذخیره سند عودت در قالب فایل اکسل",
            defaultextension=".xlsx",filetypes=(("فایل اکسل","*.xlsx"),),
            initialfile="سند_عودت_{}.xlsx".format(to_persian_digits(doc.get("document_no",""))))
        if not path:return
        footer="رسم کاسبی | سند عودت {} | توضیحات: {}".format(
            to_persian_digits(doc.get("document_no","")),doc.get("notes","") or "—")
        try:
            write_xlsx(path,"سند عودت بار",headers,rows,self.colors,footer_text=footer)
            with zipfile.ZipFile(path,"r") as workbook:
                bad=workbook.testzip()
                if bad:raise ValueError("ساختار فایل اکسل ناقص است: {}".format(bad))
            messagebox.showinfo("خروجی اکسل سند عودت","فایل سند ذخیره شد.\n{}".format(path),parent=self.frame)
        except Exception as exc:
            messagebox.showerror("خروجی اکسل سند عودت",str(exc),parent=self.frame)

    def print_selected(self):
        doc=self._selected()
        if not doc:return
        try:
            resolver = getattr(self.frame.winfo_toplevel(), "_rasme_user_display_name_resolver", None)
            document=render_consignment_return_html(doc, self.theme, resolver)
            path=Path(tempfile.gettempdir())/"RasmeKasebi"/"print"/"consignment_return_{}.html".format(uuid.uuid4().hex[:10])
            path.parent.mkdir(parents=True,exist_ok=True);path.write_text(document,encoding="utf-8")
            append_attachment_count_note(path, self.attachments, "consignment_return", doc.get("id"), "سند عودت بار")
            open_local_html_file(str(path))
        except Exception as exc:messagebox.showerror("چاپ سند عودت",str(exc),parent=self.frame)
