"""Centered first-run business profile form and profile editor."""
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from pathlib import Path

from rasme_kasebi_persian.ui.density import UI_METRICS
from rasme_kasebi_persian.ui.brand_assets import (
    get_brand_asset_paths, PRODUCT_LOGO_GRID_COLUMN,
    COMPANY_LOGO_GRID_COLUMN, HEADER_TITLE_GRID_COLUMN,
)
from rasme_kasebi_persian.ui.kodkhoda_layout import (
    theme_colors, configure_rtl_combobox, bind_mousewheel_scrolling,
    build_rtl_field_caption,
)
from rasme_shared_core.business_profile_store import BusinessProfileValidationError
from rasme_shared_core.persian_text import bind_persian_input, normalize_persian_display


COLORS = {
    "background": "#F2F6FA", "card": "#FFFFFF", "navy": "#17364F",
    "navy_2": "#214A66", "accent": "#20A6A0", "accent_soft": "#DDF4F1",
    "text": "#1D2B38", "muted": "#718096", "border": "#DCE5EC",
    "input": "#FBFCFE", "danger": "#B42332", "success": "#20845C",
}


class BusinessProfileScreen(object):
    """First-run and edit form. The card is centered inside a maximized root."""

    def __init__(self, root, service, actor_user_id, on_saved, font_family="Vazirmatn",
                 initial_profile=None, edit_mode=False, on_cancel=None,
                 theme_name="ذغالی و طلایی"):
        self.theme_name = theme_name
        palette = theme_colors(theme_name)
        self.colors = {
            "background": palette["background"], "card": palette["surface"],
            "navy": palette["navy"], "navy_2": palette["navy_2"],
            "accent": palette["accent"], "accent_soft": palette["accent_soft"],
            "text": palette["text"], "muted": palette["muted"],
            "border": palette["border"], "input": palette["input"],
            "danger": palette["danger"], "success": "#20845C",
        }
        self.root = root
        self.service = service
        self.actor_user_id = actor_user_id
        self.on_saved = on_saved
        self.font_family = font_family
        self.initial_profile = dict(initial_profile or {})
        self.edit_mode = bool(edit_mode)
        self.on_cancel = on_cancel
        self.logo_source = ""
        self.remove_logo = False
        self.logo_photo = None
        self.entries = {}
        self._build()
        self._load_values()

    def _build(self):
        self.frame = tk.Frame(self.root, bg=self.colors["background"])
        self.frame.pack(fill="both", expand=True)
        try:
            self.root.update_idletasks()
            available_height = self.root.winfo_height()
            available_width = self.root.winfo_width()
            if available_height <= 1:
                available_height = self.root.winfo_screenheight()
            if available_width <= 1:
                available_width = self.root.winfo_screenwidth()
        except tk.TclError:
            available_height, available_width = 720, 1280
        card_width = min(UI_METRICS["form_max_width"], max(840, available_width - 120))
        # Let the card shrink on short laptop displays; the form body scrolls,
        # while the reserved bottom action strip must remain on-screen.
        card_height = min(
            UI_METRICS["form_max_height"],
            max(320, available_height - UI_METRICS["form_vertical_margin"]),
        )
        self.card = tk.Frame(
            self.frame, bg=self.colors["card"],
            highlightbackground=self.colors["border"], highlightthickness=1,
            width=card_width, height=card_height,
        )
        self.card.place(relx=0.5, rely=0.49, anchor="center")
        self.card.pack_propagate(False)

        self._build_header()
        self._build_title()
        # Reserve the footer against the bottom edge before packing the
        # expanding, scrollable form body.  Vazirmatn has taller font metrics
        # than Tahoma on many Windows setups; packing the body first can make
        # it keep its requested height and push the save action below the card.
        self._build_footer()
        self._build_scroll_body()

    def _load_brand_image(self, path):
        """Load a pre-rendered, high-quality header PNG without coarse subsampling."""
        image = tk.PhotoImage(master=self.root, file=str(path))
        # Business-profile logos follow the compact header scale used by the
        # rest of the application instead of the oversized artwork dimensions.
        target_size = 68
        largest = max(image.width(), image.height())
        factor = max(1, (largest + target_size - 1) // target_size)
        if factor > 1:
            image = image.subsample(factor, factor)
        return image

    def _build_header(self):
        brand = get_brand_asset_paths(self.theme_name)
        # Keep the approved logo dimensions. The company identity is on the
        # visual left, the product identity on the visual right, and the
        # first-run heading is centered independently of both image widths.
        row = tk.Frame(self.card, bg=self.colors["card"], height=UI_METRICS["form_header_height"])
        row.pack(fill="x", padx=16, pady=(4, 1))
        row.pack_propagate(False)
        row.grid_rowconfigure(0, weight=1)
        row.grid_columnconfigure(0, weight=1, uniform="brand_header")
        row.grid_columnconfigure(1, weight=3)
        row.grid_columnconfigure(2, weight=1, uniform="brand_header")

        self._brand_photos = []
        self.company_header_path = brand["company_header_theme"]
        company_photo = self._load_brand_image(self.company_header_path)
        self._brand_photos.append(company_photo)
        self.company_header_label = tk.Label(row, image=company_photo, bg=self.colors["card"], bd=0)
        self.company_header_label.grid(
            row=0, column=COMPANY_LOGO_GRID_COLUMN, sticky="w", padx=(8, 4), pady=3
        )

        self.header_title_label = tk.Label(
            row,
            text="راه‌اندازی کسب‌وکار" if not self.edit_mode else "ویرایش مشخصات کسب‌وکار",
            font=(self.font_family, 15, "bold"), bg=self.colors["card"], fg=self.colors["navy"],
            anchor="center", justify="center",
        )
        self.header_title_label.grid(row=0, column=HEADER_TITLE_GRID_COLUMN, sticky="nsew", padx=8)

        product_key = {
            "آبی سرمه‌ای و فیروزه‌ای": "rasme_header_navy_teal",
            "آبی آسمانی و سفید": "rasme_header_sky_blue",
            "ذغالی و طلایی": "rasme_header_charcoal_gold",
        }.get(self.theme_name, "rasme_header_charcoal_gold")
        self.product_header_path = brand[product_key]
        product_photo = self._load_brand_image(self.product_header_path)
        self._brand_photos.append(product_photo)
        self.product_header_label = tk.Label(row, image=product_photo, bg=self.colors["card"], bd=0)
        self.product_header_label.grid(
            row=0, column=PRODUCT_LOGO_GRID_COLUMN, sticky="e", padx=(4, 8), pady=3
        )
        tk.Frame(self.card, bg=self.colors["accent"], height=2).pack(fill="x", padx=22, pady=(1, 4))

    def _build_title(self):
        title = "مشخصات کسب‌وکار و اطلاعات قانونی" if not self.edit_mode else "مشخصات ثبت‌شده کسب‌وکار"
        subtitle = (
            "اطلاعات این صفحه در سربرگ فاکتورها و گزارش‌ها استفاده می‌شود. موارد ستاره‌دار الزامی هستند. "
            "تنظیمات ریال/تومان، صندوق‌ها و حساب‌های بانکی در مرحله بعد انجام می‌شود."
        )
        tk.Label(
            self.card, text=title, font=(self.font_family, UI_METRICS["form_title_font"], "bold"),
            bg=self.colors["card"], fg=self.colors["navy"], anchor="center", justify="center",
        ).pack(fill="x", padx=28, pady=(3, 1))
        tk.Label(
            self.card, text=subtitle, font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["muted"], anchor="center", justify="center",
        ).pack(fill="x", padx=28, pady=(0, 5))

    def _build_scroll_body(self):
        body = tk.Frame(self.card, bg=self.colors["card"])
        body.pack(fill="both", expand=True, padx=12, pady=(0, 1))
        self.canvas = tk.Canvas(body, bg=self.colors["card"], bd=0, highlightthickness=0)
        scrollbar = ttk.Scrollbar(body, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.form_body = tk.Frame(self.canvas, bg=self.colors["card"])
        self.canvas_window = self.canvas.create_window((0, 0), window=self.form_body, anchor="nw")
        self.form_body.bind("<Configure>", self._update_scroll_region)
        self.canvas.bind("<Configure>", self._resize_form_body)

        self._build_identity_section()
        self._build_contact_section()
        self._build_address_section()
        self._build_logo_section()
        bind_mousewheel_scrolling(self.canvas, body, axis="y")

    def _update_scroll_region(self, _event=None):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _resize_form_body(self, event):
        self.canvas.itemconfigure(self.canvas_window, width=event.width)

    def _section(self, title):
        panel = tk.Frame(
            self.form_body, bg=self.colors["card"],
            highlightbackground=self.colors["border"], highlightthickness=1,
        )
        panel.pack(fill="x", padx=4, pady=(2, 4))
        build_rtl_field_caption(
            panel, title, self.font_family, 9, self.colors["accent_soft"],
            self.colors["navy"], bold=True,
        ).pack(fill="x", padx=1, pady=1, ipady=3)
        content = tk.Frame(panel, bg=self.colors["card"])
        content.pack(fill="x", padx=7, pady=4)
        content.grid_columnconfigure(0, weight=1)
        content.grid_columnconfigure(1, weight=1)
        return content

    def _field(self, parent, key, label, row, column, required=False, width=48):
        block = tk.Frame(parent, bg=self.colors["card"])
        block.grid(row=row, column=column, sticky="ew", padx=5, pady=2)
        block.grid_columnconfigure(0, weight=1)
        suffix = " *" if required else ""
        label_widget = build_rtl_field_caption(
            block, label + suffix, self.font_family, 8, self.colors["card"],
            self.colors["text"], bold=True,
        )
        label_widget.pack(fill="x", pady=(0, 2), anchor="e")
        entry = tk.Entry(
            block, font=(self.font_family, 9), justify="right", relief="flat", bd=0,
            bg=self.colors["input"], fg=self.colors["text"], insertbackground=self.colors["navy"],
            highlightthickness=1, highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"], width=width,
        )
        entry.pack(fill="x", ipady=3)
        bind_persian_input(entry, convert_digits=key not in ("email", "website"))
        self.entries[key] = entry
        return block, entry, label_widget

    def _build_identity_section(self):
        grid = self._section("۱. هویت تجاری و قانونی")
        self._field(grid, "business_name", "نام تجاری / عنوان بنگاه", 0, 1, True)
        type_block = tk.Frame(grid, bg=self.colors["card"])
        type_block.grid(row=0, column=0, sticky="ew", padx=7, pady=4)
        build_rtl_field_caption(
            type_block, "نوع مؤدی *", self.font_family, 8, self.colors["card"],
            self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 2), anchor="e")
        self.taxpayer_type_var = tk.StringVar(value="")
        self.taxpayer_type_combo = ttk.Combobox(
            type_block, textvariable=self.taxpayer_type_var, values=("حقیقی", "حقوقی"),
            state="readonly", justify="right", font=(self.font_family, 9),
        )
        self.taxpayer_type_combo.pack(fill="x", ipady=3)
        configure_rtl_combobox(
            self.taxpayer_type_combo, self.font_family, 9,
            self.theme_name, theme_colors(self.theme_name),
        )
        self.taxpayer_type_combo.bind("<<ComboboxSelected>>", self._taxpayer_type_changed)

        self.legal_name_block, self.legal_name_entry, self.legal_name_label = self._field(
            grid, "legal_name", "نام و نام خانوادگی مؤدی", 1, 1, True
        )
        self.identity_block, self.identity_entry, self.identity_label = self._field(
            grid, "national_or_company_id", "کد ملی مؤدی", 1, 0, True
        )
        self.economic_block, self.economic_entry, _ = self._field(
            grid, "economic_code", "کد اقتصادی", 2, 1, True
        )
        self.registration_block, self.registration_entry, _ = self._field(
            grid, "registration_number", "شماره ثبت شخص حقوقی", 2, 0, False
        )
        activity_block = tk.Frame(grid, bg=self.colors["card"])
        activity_block.grid(row=3, column=0, columnspan=2, sticky="ew", padx=7, pady=4)
        build_rtl_field_caption(
            activity_block, "شرح زمینه فعالیت (اختیاری)", self.font_family, 8,
            self.colors["card"], self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 2), anchor="e")
        activity_host = tk.Frame(activity_block, bg=self.colors["card"])
        activity_host.pack(fill="x")
        self.business_activity_text = tk.Text(
            activity_host, height=3, wrap="word", undo=True, maxundo=-1,
            font=(self.font_family, 9), bg=self.colors["input"], fg=self.colors["text"],
            relief="flat", bd=0, highlightthickness=1,
            highlightbackground=self.colors["border"], highlightcolor=self.colors["accent"],
            padx=6, pady=4,
        )
        activity_scrollbar = ttk.Scrollbar(
            activity_host, orient="vertical", command=self.business_activity_text.yview,
        )
        self.business_activity_text.configure(yscrollcommand=activity_scrollbar.set)
        activity_scrollbar.pack(side="left", fill="y")
        self.business_activity_text.pack(side="right", fill="both", expand=True)
        bind_persian_input(self.business_activity_text, convert_digits=True)
        self._align_business_activity_text = self._configure_right_aligned_text(self.business_activity_text)
        self.entries["business_activity"] = self.business_activity_text
        hint = tk.Label(
            grid, text="برای مؤدی حقیقی: کد ملی ۱۰ رقمی؛ برای شخص حقوقی: شناسه ملی ۱۱ رقمی.",
            font=(self.font_family, 7), bg=self.colors["card"], fg=self.colors["muted"], anchor="e",
        )
        hint.grid(row=4, column=0, columnspan=2, sticky="ew", padx=7, pady=3)
        self._taxpayer_type_changed()

    def _build_contact_section(self):
        grid = self._section("۲. اطلاعات تماس")
        self._field(grid, "phone_primary", "تلفن اصلی", 0, 1, True)
        self._field(grid, "mobile", "تلفن همراه (اختیاری)", 0, 0)
        self._field(grid, "phone_secondary", "تلفن دوم (اختیاری)", 1, 1)
        self._field(grid, "email", "نشانی رایانامه (اختیاری)", 1, 0)
        self._field(grid, "website", "نشانی وبگاه (اختیاری)", 2, 1)
        tk.Label(
            grid, text="عددها در این فرم به شکل رقم‌های فارسی نمایش داده می‌شوند.",
            font=(self.font_family, 7), bg=self.colors["card"], fg=self.colors["muted"], anchor="e",
        ).grid(row=2, column=0, sticky="ew", padx=7, pady=4)

    def _configure_right_aligned_text(self, widget):
        """Keep multi-line Persian text right-aligned while typing and pasting."""
        tag_name = "persian_right_alignment"
        widget.tag_configure(tag_name, justify="right")

        def apply_alignment():
            try:
                if widget.winfo_exists():
                    # Include the trailing newline so the empty first paragraph
                    # is already right-aligned before the first character is typed.
                    widget.tag_add(tag_name, "1.0", "end")
                    widget.tag_raise(tag_name)
            except tk.TclError:
                pass

        def schedule_alignment(_event=None):
            try:
                widget.after_idle(apply_alignment)
            except tk.TclError:
                pass

        def on_modified(_event=None):
            try:
                if widget.edit_modified():
                    widget.edit_modified(False)
                    schedule_alignment()
            except tk.TclError:
                pass

        for sequence in ("<KeyRelease>", "<<Paste>>", "<<Cut>>", "<FocusOut>"):
            widget.bind(sequence, schedule_alignment, add="+")
        # <<Modified>> also covers programmatic insertion, drag/drop and
        # context-menu paste, not just keyboard events.
        widget.bind("<<Modified>>", on_modified, add="+")
        try:
            widget.edit_modified(False)
        except tk.TclError:
            pass
        apply_alignment()
        return apply_alignment

    def _build_address_section(self):
        grid = self._section("۳. نشانی کسب‌وکار")
        self._field(grid, "province", "استان (اختیاری)", 0, 1)
        self._field(grid, "city", "شهر", 0, 0, True)
        self._field(grid, "postal_code", "کد پستی (۱۰ رقم، اختیاری)", 1, 1)
        address_block = tk.Frame(grid, bg=self.colors["card"])
        address_block.grid(row=2, column=0, columnspan=2, sticky="ew", padx=7, pady=4)
        build_rtl_field_caption(
            address_block, "نشانی کامل *", self.font_family, 8, self.colors["card"],
            self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 2), anchor="e")
        self.address_text = tk.Text(
            address_block, height=2, wrap="word", font=(self.font_family, 9),
            bg=self.colors["input"], fg=self.colors["text"], relief="flat", bd=0,
            highlightthickness=1, highlightbackground=self.colors["border"],
            highlightcolor=self.colors["accent"], padx=6, pady=5,
        )
        self.address_text.pack(fill="x")
        bind_persian_input(self.address_text, convert_digits=True)
        self._align_address_text = self._configure_right_aligned_text(self.address_text)
        self.entries["address"] = self.address_text
        notes_block = tk.Frame(grid, bg=self.colors["card"])
        notes_block.grid(row=3, column=0, columnspan=2, sticky="ew", padx=7, pady=4)
        build_rtl_field_caption(
            notes_block, "توضیحات (اختیاری)", self.font_family, 8,
            self.colors["card"], self.colors["text"], bold=True,
        ).pack(fill="x", pady=(0, 2), anchor="e")
        self.notes_text = tk.Text(
            notes_block, height=2, wrap="word", font=(self.font_family, 8),
            bg=self.colors["input"], fg=self.colors["text"], relief="flat", bd=0,
            highlightthickness=1, highlightbackground=self.colors["border"], padx=6, pady=4,
        )
        self.notes_text.pack(fill="x")
        bind_persian_input(self.notes_text, convert_digits=True)
        self._align_notes_text = self._configure_right_aligned_text(self.notes_text)
        self.entries["notes"] = self.notes_text

    def _build_logo_section(self):
        panel = self._section("۴. لوگوی اختصاصی بنگاه (اختیاری)")
        row = tk.Frame(panel, bg=self.colors["card"])
        row.grid(row=0, column=0, columnspan=2, sticky="ew", padx=7, pady=3)
        self.logo_preview = tk.Label(
            row, text="بدون لوگوی اختصاصی", width=22, height=3,
            bg=self.colors["input"], fg=self.colors["muted"],
            highlightthickness=1, highlightbackground=self.colors["border"],
        )
        self.logo_preview.pack(side="right", padx=(0, 12))
        actions = tk.Frame(row, bg=self.colors["card"])
        actions.pack(side="right", fill="y")
        tk.Button(
            actions, text="انتخاب تصویر پی‌ان‌جی", command=self._choose_logo,
            font=(self.font_family, 8, "bold"), bg=self.colors["accent_soft"], fg=self.colors["navy"],
            activebackground=self.colors["accent"], activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=12, pady=6, cursor="hand2",
        ).pack(anchor="e", pady=(2, 6))
        tk.Button(
            actions, text="حذف لوگوی اختصاصی", command=self._remove_logo,
            font=(self.font_family, 8), bg=self.colors["card"], fg=self.colors["danger"],
            activebackground=self.colors["card"], relief="flat", bd=0,
            padx=8, pady=4, cursor="hand2",
        ).pack(anchor="e")
        tk.Label(
            row, text="فقط لوگوی کسب‌وکار خودت؛ نشان‌های رسمی رسم کاسبی و الماس جداگانه و ثابت باقی می‌مانند.\nتصویر با قالب پی‌ان‌جی تا ۵ مگابایت؛ فایل اصلی با کیفیت خودش نگهداری می‌شود.",
            font=(self.font_family, 7), bg=self.colors["card"], fg=self.colors["muted"],
            anchor="e", justify="right",
        ).pack(side="left", fill="x", expand=True, padx=10)
        if self.initial_profile.get("logo_path"):
            self._show_logo(self.initial_profile["logo_path"])

    def _build_footer(self):
        footer = tk.Frame(self.card, bg=self.colors["card"], height=46)
        # A bottom-side pack reserves a permanent action area.  The scrollable
        # form body is packed afterwards and may shrink/scroll without hiding
        # this button when the selected font or Windows display scaling is taller.
        footer.pack(side="bottom", fill="x", padx=22, pady=(2, 9))
        footer.pack_propagate(False)
        self.status_var = tk.StringVar(value="")
        # Reserve space for the primary action before allowing the status text
        # to expand. Packing the expanding label first can consume the whole
        # footer width on some Windows DPI/geometry combinations and hide the
        # save button even though it remains reachable from the keyboard.
        action_text = "ذخیره تغییرات" if self.edit_mode else "ذخیره اطلاعات و ورود به برنامه"
        self.save_button = tk.Button(
            footer, text=action_text, command=self._submit,
            font=(self.font_family, 8, "bold"), bg=self.colors["accent"], fg="#FFFFFF",
            activebackground=self.colors["navy_2"], activeforeground="#FFFFFF",
            relief="flat", bd=0, padx=9, pady=3, cursor="hand2",
        )
        self.save_button.pack(side="right", padx=5, pady=4)
        if self.edit_mode and self.on_cancel:
            self.cancel_button = tk.Button(
                footer, text="بازگشت", command=self.on_cancel,
                font=(self.font_family, 9), bg=self.colors["accent_soft"], fg=self.colors["navy"],
                relief="flat", bd=0, padx=7, pady=2, cursor="hand2",
            )
            self.cancel_button.pack(side="right", padx=5, pady=4)
        self.status_label = tk.Label(
            footer, textvariable=self.status_var, font=(self.font_family, 8),
            bg=self.colors["card"], fg=self.colors["danger"], anchor="e",
        )
        self.status_label.pack(side="left", fill="x", expand=True, padx=(8, 12))

    def _taxpayer_type_changed(self, _event=None):
        taxpayer_type = self.taxpayer_type_var.get()
        if taxpayer_type == "حقوقی":
            self.legal_name_label.configure(text="نام رسمی ثبت‌شده شخص حقوقی *")
            self.identity_label.configure(text="شناسه ملی شخص حقوقی *")
            self.registration_block.grid()
        else:
            self.legal_name_label.configure(text="نام و نام خانوادگی مؤدی *")
            self.identity_label.configure(text="کد ملی مؤدی *")
            self.registration_block.grid_remove()
            if hasattr(self, "registration_entry"):
                self.registration_entry.delete(0, "end")

    def _choose_logo(self):
        path = filedialog.askopenfilename(
            parent=self.root, title="انتخاب لوگوی اختصاصی کسب‌وکار",
            filetypes=[("تصویر پی‌ان‌جی", "*.png")],
        )
        if not path:
            return
        try:
            candidate = Path(path)
            if candidate.suffix.lower() != ".png" or candidate.stat().st_size > 5 * 1024 * 1024:
                raise ValueError("فقط تصویر با قالب پی‌ان‌جی و حجم حداکثر ۵ مگابایت قابل انتخاب است.")
            # Validate that Tk can decode the PNG before accepting it.
            preview = tk.PhotoImage(master=self.root, file=str(candidate))
            self.logo_source = str(candidate)
            self.remove_logo = False
            self._show_photo(preview)
        except Exception as exc:
            messagebox.showerror("خطا در انتخاب تصویر", "تصویر انتخاب‌شده قابل خواندن نیست یا قالب آن پشتیبانی نمی‌شود.", parent=self.root)

    def _show_photo(self, image):
        largest = max(image.width(), image.height())
        factor = max(1, (largest + 96 - 1) // 96)
        if factor > 1:
            image = image.subsample(factor, factor)
        self.logo_photo = image
        self.logo_preview.configure(image=image, text="", width=0, height=0)

    def _show_logo(self, path):
        try:
            image = tk.PhotoImage(master=self.root, file=str(path))
            self._show_photo(image)
        except Exception:
            self.logo_preview.configure(text="لوگوی ثبت‌شده موجود است")

    def _remove_logo(self):
        self.logo_source = ""
        self.remove_logo = True
        self.logo_photo = None
        self.logo_preview.configure(image="", text="بدون لوگوی اختصاصی", width=22, height=3)

    def _load_values(self):
        profile = self.initial_profile
        for key, widget in self.entries.items():
            if key in ("address", "notes", "business_activity"):
                continue
            value = str(profile.get(key) or "")
            value = normalize_persian_display(
                value, convert_digits=key not in ("email", "website")
            )
            if value:
                widget.insert(0, value)
        self.taxpayer_type_var.set(profile.get("taxpayer_type", ""))
        self._taxpayer_type_changed()
        self.address_text.insert("1.0", normalize_persian_display(profile.get("address", "")))
        self.notes_text.insert("1.0", normalize_persian_display(profile.get("notes", "")))
        self.business_activity_text.insert("1.0", normalize_persian_display(profile.get("business_activity", "")))
        self._align_address_text()
        self._align_notes_text()
        self._align_business_activity_text()

    def _collect(self):
        data = {}
        for key, widget in self.entries.items():
            if key in ("address", "notes", "business_activity"):
                data[key] = widget.get("1.0", "end-1c").strip()
            else:
                data[key] = widget.get().strip()
        data["taxpayer_type"] = self.taxpayer_type_var.get()
        for key, value in list(data.items()):
            data[key] = normalize_persian_display(
                value, convert_digits=key not in ("email", "website")
            ).strip()
        return data

    def _submit(self):
        self.save_button.configure(state="disabled")
        self.status_var.set("در حال بررسی اطلاعات...")
        self.root.update_idletasks()
        try:
            profile = self.service.save_profile(
                self._collect(), self.actor_user_id,
                logo_source=self.logo_source or None,
                remove_logo=self.remove_logo,
            )
        except (BusinessProfileValidationError, ValueError, OSError) as exc:
            self.status_var.set(str(exc))
            self.save_button.configure(state="normal")
            return
        except Exception as exc:
            self.status_var.set("ذخیره اطلاعات انجام نشد. لطفاً موارد واردشده را بررسی و دوباره تلاش کنید.")
            self.save_button.configure(state="normal")
            return
        self.status_var.set("اطلاعات کسب‌وکار با موفقیت ذخیره شد.")
        self.on_saved(profile)

    def destroy(self):
        try:
            self.frame.destroy()
        except tk.TclError:
            pass
