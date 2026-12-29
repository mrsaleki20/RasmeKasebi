"""Approved light themes for the Qt interface."""

THEME_DEFAULT = "سبز جنگلی و طلایی"

THEMES = {
    "سبز جنگلی و طلایی": {
        "background": "#F4F2E9",
        "surface": "#FFFFFF",
        "surface_alt": "#F8F7F1",
        "navigation": "#183F35",
        "navigation_hover": "#28594B",
        "primary": "#1F5A47",
        "accent": "#C9A84C",
        "accent_soft": "#F3EBD4",
        "text": "#26352F",
        "muted": "#718078",
        "border": "#E4DDCA",
        "success": "#25805A",
        "warning": "#B7791F",
        "danger": "#B94742",
        "info": "#347DA0",
    },
    "ذغالی و طلایی": {
        "background": "#F3F2EF",
        "surface": "#FFFFFF",
        "surface_alt": "#F8F7F3",
        "navigation": "#292D32",
        "navigation_hover": "#414850",
        "primary": "#3B4148",
        "accent": "#D8B64C",
        "accent_soft": "#F6F0D9",
        "text": "#262B30",
        "muted": "#747A80",
        "border": "#DED9CB",
        "success": "#287C58",
        "warning": "#AD771C",
        "danger": "#C84B43",
        "info": "#557D9B",
    },
    "آبی سرمه‌ای و طلایی": {
        "background": "#EFF4F7",
        "surface": "#FFFFFF",
        "surface_alt": "#F5F8FA",
        "navigation": "#173C58",
        "navigation_hover": "#285B79",
        "primary": "#245775",
        "accent": "#D4B65A",
        "accent_soft": "#F5F0E0",
        "text": "#233440",
        "muted": "#6E7F89",
        "border": "#D8E1E6",
        "success": "#277B61",
        "warning": "#B7791F",
        "danger": "#B94742",
        "info": "#347DA0",
    },
}


def resolve_theme(name=None):
    """Return a defensive palette copy and a normalized theme name."""
    selected = name if name in THEMES else THEME_DEFAULT
    return selected, dict(THEMES[selected])


def build_stylesheet(theme_name=None):
    """Build a restrained, light Qt stylesheet with readable Persian controls."""
    selected, colors = resolve_theme(theme_name)
    return """
    QWidget {{
        background: {background}; color: {text};
        font-family: 'Vazirmatn', 'Tahoma'; font-size: 9pt;
    }}
    QMainWindow {{ background: {background}; }}
    QLabel {{ color: {text}; }}
    QFrame#rasmeCard {{
        background: {surface}; border: 1px solid {border}; border-radius: 12px;
    }}
    QFrame#rasmeSidebar {{
        background: {navigation}; border: 0; border-radius: 16px;
    }}
    QLabel#rasmeMuted {{ color: {muted}; }}
    QLabel#rasmePageTitle {{ color: #173F32; font-size: 20pt; font-weight: 800; }}
    QLabel#rasmeSectionTitle {{ color: {text}; font-size: 11pt; font-weight: 700; }}
    QPushButton {{
        background: {surface}; color: {text}; border: 1px solid {border};
        border-radius: 8px; padding: 8px 12px; text-align: right;
    }}
    QPushButton[rasme_text_alignment="physical-right"] {{
        text-align: right; padding-right: 14px; padding-left: 10px;
    }}
    QPushButton[rasme_absolute_text_alignment="true"] {{
        text-align: right;
    }}
    QLabel#rasmeButtonText {{ background: transparent; border: 0; }}
    QPushButton#rasmeNavSectionButton QLabel#rasmeNavSectionText {{
        color: #FFFFFF; background: transparent; border: 0; font-weight: 800;
    }}
    QPushButton#rasmeNavSectionButton QLabel#rasmeNavArrow {{
        color: {accent}; background: transparent; border: 0;
        font-family: 'Segoe UI Symbol', 'Arial Unicode MS', 'Tahoma';
        font-size: 9pt; font-weight: 600;
    }}
    QPushButton#rasmeNavSubmenuButton QLabel#rasmeButtonText {{ color: #E8EEE9; }}
    QPushButton#rasmeNavSubmenuButton[active="true"] QLabel#rasmeButtonText {{ color: {navigation}; font-weight: 800; }}
    QPushButton#rasmeActionButton QLabel#rasmeButtonText {{ color: {text}; font-weight: 600; }}
    QPushButton#rasmePrimaryAction QLabel#rasmeButtonText {{ color: #FFFFFF; font-weight: 800; }}
    QPushButton:disabled QLabel#rasmeButtonText {{ color: {muted}; }}
    QPushButton:hover {{ background: {accent_soft}; border-color: {accent}; }}
    QPushButton:pressed {{ background: {accent}; color: {navigation}; }}
    QLineEdit, QComboBox, QTextEdit, QPlainTextEdit {{
        background: {surface}; color: {text}; border: 1px solid {border};
        border-radius: 7px; padding: 6px 9px; selection-background-color: {accent};
        selection-color: {navigation};
    }}
    QComboBox {{ text-align: right; padding-right: 10px; }}
    QComboBox QAbstractItemView {{ background: {surface}; color: {text};
        selection-background-color: {accent_soft}; text-align: right; }}
    QCheckBox, QRadioButton {{ spacing: 7px; padding: 3px; }}
    QPushButton#rasmePrimary {{
        background: {primary}; color: #FFFFFF; border: 1px solid {primary};
        font-weight: 700;
    }}
    QPushButton#rasmePrimary:hover {{ background: {navigation_hover}; }}
    QFrame#rasmeBrandCard {{
        background-color: {navigation_hover};
        border: 1px solid {accent}; border-radius: 12px;
    }}
    QFrame#rasmeBrandCard QLabel {{ background: transparent; border: 0; }}
    /* Keep the scroll-area viewport on the sidebar color too. Qt paints the
       internal viewport separately from QScrollArea, and otherwise may show
       its native white background behind transparent navigation widgets. */
    QScrollArea#rasmeNavigationScroll,
    QScrollArea#rasmeNavigationScroll QWidget#qt_scrollarea_viewport,
    QWidget#rasmeNavigationHost,
    QWidget#rasmeNavSubmenu {{
        background-color: {navigation}; border: 0;
    }}
    QWidget#rasmeNavSectionContentHost {{ background: transparent; border: 0; }}
    QLabel#rasmeBrandCompany {{ color: {accent}; font-size: 9pt; font-weight: 800; }}
    QLabel#rasmeBrandTitle {{ color: #FFFFFF; font-size: 15pt; font-weight: 900; }}
    QLabel#rasmeBrandSubtitle {{ color: #F1F4F0; font-size: 8.5pt; font-weight: 600; }}
    QLabel#rasmeSidebarVersion {{ color: #E5EDE8; font-size: 8pt; }}
    QPushButton#rasmeNavSectionButton {{
        background-color: {navigation}; color: #FFFFFF; border: 1px solid transparent;
        border-radius: 8px; min-height: 22px; padding: 0;
        text-align: right; font-weight: 700;
    }}
    QPushButton#rasmeNavSectionButton:hover {{ background: {navigation_hover}; }}
    QPushButton#rasmeNavSectionButton:checked,
    QPushButton#rasmeNavSectionButton[expanded="true"] {{
        background: rgba(255,255,255,0.14); border-color: rgba(255,255,255,0.16);
        color: #FFFFFF;
    }}
    QPushButton#rasmeNavSubmenuButton {{
        background-color: {navigation}; color: #E8EEE9; border: 0;
        border-radius: 7px; padding: 8px 24px 8px 8px; text-align: right;
    }}
    QPushButton#rasmeNavSubmenuButton:hover {{ background: {navigation_hover}; color: #FFFFFF; }}
    QPushButton#rasmeNavSubmenuButton[active="true"] {{
        background: {accent}; color: {navigation}; font-weight: 800;
    }}
    QPushButton#rasmeActionButton {{
        background: {surface}; color: {text}; border: 1px solid {border};
        border-radius: 8px; padding: 9px 14px 9px 10px; text-align: right;
        font-weight: 600;
    }}
    QPushButton#rasmeActionButton:hover {{ background: {accent_soft}; border-color: {accent}; }}
    QPushButton#rasmePrimaryAction {{
        background: {primary}; color: #FFFFFF; border: 1px solid {primary};
        border-radius: 8px; padding: 9px 14px 9px 10px; text-align: right;
        font-weight: 800;
    }}
    QPushButton#rasmePrimaryAction:hover {{ background: {navigation_hover}; }}
    QFrame#rasmeHeader {{
        background: #FFFFFF; border: 1px solid {border}; border-radius: 13px;
    }}
    QLabel#rasmeHeaderSubtitle {{ color: #53665D; font-size: 10pt; font-weight: 500; }}
    QFrame#rasmeHeaderControl, QFrame#rasmeHeaderUser {{
        background: #F7F8F4; border: 1px solid #DCE4DD; border-radius: 10px;
    }}
    QLabel#rasmeHeaderCaption {{ color: #354D42; font-size: 8.5pt; font-weight: 700; }}
    QLabel#rasmeHeaderUserName {{ color: #173F32; font-size: 10pt; font-weight: 800; }}
    QLabel#rasmeHeaderUserHint {{ color: #53665D; font-size: 8.5pt; }}
    QLabel#rasmeMetricValue {{ color: {text}; font-size: 17pt; font-weight: 800; }}
    QScrollArea {{ background: transparent; border: 0; }}
    QScrollBar:vertical {{
        background: {surface_alt}; width: 10px; margin: 3px; border-radius: 5px;
    }}
    QScrollBar::handle:vertical {{ background: {border}; min-height: 28px; border-radius: 5px; }}
    QScrollBar::handle:vertical:hover {{ background: {muted}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QTableWidget {{ background: {surface}; alternate-background-color: {surface_alt};
        border: 1px solid {border}; border-radius: 8px; gridline-color: {border}; }}
    QHeaderView::section {{ background: {surface_alt}; color: {text};
        border: 0; border-bottom: 1px solid {border}; padding: 8px; font-weight: 700; }}
    QProgressBar {{ border: 0; border-radius: 4px; background: {accent_soft};
        text-align: center; min-height: 8px; max-height: 8px; }}
    QProgressBar::chunk {{ background: {primary}; border-radius: 4px; }}
    """.format(**colors)
