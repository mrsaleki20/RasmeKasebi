"""App-style local HTML preview handoff for printable reports.

On Windows, Chrome's --app mode opens an independent document window without
tabs or an address bar. The document itself remains a local, self-contained
HTML file; no network URL is used. If Chrome cannot be found, Windows' normal
file association is retained as a compatibility fallback.
"""
import json
import os
import subprocess
import sys
import html
import re
import shutil
import tempfile
import signal
from html.parser import HTMLParser
from pathlib import Path


def _find_chrome_executable():
    """Find installed Chrome on Windows without requiring a browser package."""
    if not sys.platform.startswith("win"):
        return None
    candidates = []
    app_paths = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe",
    )
    try:
        import winreg
        for app_path in app_paths:
            for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
                for view in (getattr(winreg, "KEY_WOW64_64KEY", 0), getattr(winreg, "KEY_WOW64_32KEY", 0)):
                    try:
                        key = winreg.OpenKey(hive, app_path, 0, winreg.KEY_READ | view)
                        value, _kind = winreg.QueryValueEx(key, None)
                        winreg.CloseKey(key)
                        candidates.append(value)
                    except OSError:
                        pass
    except ImportError:
        pass
    roots = [os.environ.get("LOCALAPPDATA"), os.environ.get("PROGRAMFILES"),
             os.environ.get("PROGRAMFILES(X86)")]
    for root in roots:
        if root:
            candidates.append(str(Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"))
            candidates.append(str(Path(root) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate).resolve())
    return None


def _print_browser_profile_dir():
    """Return a dedicated Chromium profile, isolated from the user's browser.

    When the application is running with an explicit data-profile override,
    keep this persistent print profile inside that same isolated data root.
    """
    isolated_data_directory = str(os.environ.get("RASME_KASEBI_DATA_DIR") or "").strip()
    if isolated_data_directory:
        return Path(isolated_data_directory).expanduser().resolve() / "PrintBrowserProfile"
    root = (os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or
            str(Path.home()))
    return Path(root) / "RasmeKasebi" / "PrintBrowserProfile"


def _disable_chromium_print_headers(profile_dir=None):
    """Persistently disable browser-generated date/title/URL print headers.

    This is written into the exact profile passed to Chromium, not the user's
    everyday browser profile.  Existing unrelated preferences are preserved.
    """
    profile_dir = Path(profile_dir or _print_browser_profile_dir())
    default_dir = profile_dir / "Default"
    default_dir.mkdir(parents=True, exist_ok=True)
    preferences_path = default_dir / "Preferences"
    try:
        values = json.loads(preferences_path.read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            values = {}
    except (OSError, ValueError, TypeError):
        values = {}
    printing = values.get("printing")
    if not isinstance(printing, dict):
        printing = {}
        values["printing"] = printing
    printing["print_header_footer"] = False
    temp_path = preferences_path.with_name("Preferences.rasme.tmp")
    with temp_path.open("w", encoding="utf-8") as stream:
        json.dump(values, stream, ensure_ascii=False, sort_keys=True)
        stream.flush()
        try:
            os.fsync(stream.fileno())
        except OSError:
            pass
    os.replace(str(temp_path), str(preferences_path))
    return profile_dir


def append_attachment_count_note(path, attachment_service, entity_type, entity_id, document_label):
    """Append a visible attachment-count note to a single printed document.

    The count is read from active attachment records at print time.  A lookup
    failure must not prevent a valid business document from being printed.
    """
    if attachment_service is None or entity_id in (None, ""):
        return 0
    try:
        counts = attachment_service.counts_for_documents(str(entity_type), [str(entity_id)])
        count = int(counts.get(str(entity_id), 0) or 0)
    except Exception:
        return 0
    if count <= 0:
        return 0
    try:
        local_path = Path(path)
        source = local_path.read_text(encoding="utf-8")
        marker = 'class="attachment-count-note"'
        if marker in source:
            return count
        from rasme_shared_core.persian_text import to_persian_digits
        count_text = to_persian_digits(count)
        noun = "(۱) مدرک مستند" if count == 1 else "({}) مدرک مستند".format(count_text)
        message = "این {}، {} دارد.".format(str(document_label or "سند"), noun)
        block = (
            '<div class="attachment-count-note" lang="fa" dir="rtl" role="note">{}</div>'
            .format(html.escape(message, quote=True))
        )
        style = (
            '<style id="rasme-attachment-count-style">'
            '.attachment-count-note{direction:rtl;text-align:right;unicode-bidi:plaintext;'
            'margin:9px 0 0;padding:7px 10px;border:1px solid #cbd5e1;border-radius:3px;'
            'font:9pt Vazirmatn,Tahoma,sans-serif;line-height:1.7;page-break-inside:avoid;break-inside:avoid;}'
            '</style>'
        )
        if "</head>" in source.lower():
            index = source.lower().find("</head>")
            source = source[:index] + style + source[index:]
        if "</body>" in source.lower():
            index = source.lower().rfind("</body>")
            source = source[:index] + block + source[index:]
        else:
            source += block
        local_path.write_text(source, encoding="utf-8")
        return count
    except (OSError, UnicodeError, ValueError):
        return 0


def _apply_saved_print_preferences(local_path):
    """Update the generated local HTML using the app's persistent print settings."""
    try:
        from rasme_kasebi_persian.ui.print_preferences import apply_print_preferences
        original = local_path.read_text(encoding="utf-8")
        adjusted = apply_print_preferences(original)
        if adjusted != original:
            local_path.write_text(adjusted, encoding="utf-8")
    except (ImportError, OSError, UnicodeError, ValueError):
        # A report must remain printable even if the optional preference file
        # is damaged; defaults are applied by the normal builder where possible.
        return False
    return True


def open_local_html_file(path, apply_preferences=True):
    """Open a printable local HTML file in a standalone app-style window.

    Returns True when the operating system accepted the open request. The
    preview is a regular local HTML document and its print button uses the
    installed rendering engine. Chrome app mode hides tabs and the address bar.
    """
    local_path = Path(path).expanduser().resolve()
    if local_path.suffix.lower() not in (".html", ".htm"):
        raise ValueError("فقط پرونده‌های صفحه‌وب محلی قابل باز کردن هستند.")
    if not local_path.is_file():
        raise FileNotFoundError(str(local_path))
    if apply_preferences:
        _apply_saved_print_preferences(local_path)

    if sys.platform.startswith("win"):
        chrome = _find_chrome_executable()
        if chrome:
            profile_dir = _disable_chromium_print_headers()
            command = [
                chrome,
                "--user-data-dir=" + str(profile_dir),
                "--app=" + local_path.as_uri(),
                "--new-window",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-infobars",
                "--window-size=1280,900",
            ]
            try:
                subprocess.Popen(command, stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 close_fds=False)
                return True
            except OSError:
                pass

        startfile = getattr(os, "startfile", None)
        first_error = None
        if callable(startfile):
            try:
                startfile(str(local_path))
                return True
            except OSError as exc:
                first_error = exc
        try:
            import ctypes
            shell_execute = ctypes.windll.shell32.ShellExecuteW
            shell_execute.restype = ctypes.c_void_p
            result = shell_execute(None, "open", str(local_path), None, str(local_path.parent), 1)
            if int(result or 0) > 32:
                return True
            detail = "Windows ShellExecute returned {}".format(result)
        except Exception as exc:
            detail = str(exc)
        if first_error is not None:
            detail = "{}; {}".format(first_error, detail)
        raise OSError("باز کردن پیش‌نمایش محلی ناموفق بود: {}".format(detail))

    if sys.platform == "darwin":
        command = "open"
    else:
        command = "xdg-open"
    try:
        subprocess.Popen([command, str(local_path)], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True)
        return True
    except OSError as exc:
        raise OSError("برنامه‌ای برای باز کردن گزارش محلی پیدا نشد: {}".format(exc))


def _find_headless_browser():
    """Find Chrome/Edge/Chromium for deterministic PDF generation."""
    candidate = _find_chrome_executable()
    if candidate:
        return candidate
    for name in ("chrome", "google-chrome", "chromium", "chromium-browser", "msedge"):
        candidate = shutil.which(name)
        if candidate:
            return candidate
    return None



class _ReportTextExtractor(HTMLParser):
    """Extract visible text, nested summary fields and table rows from local report HTML."""
    BLOCK_TAGS = {"div", "section", "article", "header", "footer", "p", "li", "blockquote", "aside"}
    HEADING_TAGS = {"h1", "h2", "h3"}

    def __init__(self):
        HTMLParser.__init__(self, convert_charrefs=True)
        self.blocks = []
        self.current = []
        self.current_kind = "body"
        self.skip_depth = 0
        self.in_row = False
        self.cells = []
        self.cell = None

    def _flush(self):
        value = " ".join("".join(self.current).split())
        if value:
            self.blocks.append((self.current_kind, value))
        self.current = []
        self.current_kind = "body"

    def close(self):
        HTMLParser.close(self)
        if not self.skip_depth and not self.in_row:
            self._flush()

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style", "noscript"):
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in self.HEADING_TAGS:
            self._flush()
            self.current_kind = "title" if tag == "h1" else "heading"
        elif tag in self.BLOCK_TAGS and not self.in_row:
            self._flush()
        elif tag == "tr":
            self._flush()
            self.in_row = True
            self.cells = []
        elif tag in ("td", "th") and self.in_row:
            self.cell = []
        elif tag in ("span", "strong", "b", "em", "label", "a", "small"):
            if self.cell is not None:
                self.cell.append(" ")
            elif not self.in_row:
                self.current.append(" ")
        elif tag == "br":
            if self.cell is not None:
                self.cell.append(" ")
            elif self.in_row:
                return
            else:
                self._flush()

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("script", "style", "noscript") and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag in ("td", "th") and self.in_row and self.cell is not None:
            value = " ".join("".join(self.cell).split())
            if value:
                self.cells.append(value)
            self.cell = None
        elif tag == "tr" and self.in_row:
            if self.cells:
                self.blocks.append(("row", "  |  ".join(self.cells)))
            self.cells = []
            self.in_row = False
            self.cell = None
        elif tag in ("span", "strong", "b", "em", "label", "a", "small"):
            if self.cell is not None:
                self.cell.append(" ")
            elif not self.in_row:
                self.current.append(" ")
        elif tag in self.HEADING_TAGS:
            self._flush()
        elif tag in self.BLOCK_TAGS and not self.in_row:
            self._flush()

    def handle_data(self, data):
        if self.skip_depth:
            return
        if self.in_row and self.cell is not None:
            self.cell.append(data)
        elif not self.in_row:
            self.current.append(data)


def _rtl_pdf_text(value):
    text = str(value or "")
    try:
        import arabic_reshaper
        from bidi.algorithm import get_display
        return get_display(arabic_reshaper.reshape(text), base_dir="R")
    except Exception:
        # Do not reverse mixed Persian/Latin text by hand. The document remains
        # readable with an RTL-capable font and shaping packages are installed
        # as normal application dependencies.
        return text


def _render_html_fallback(source, target):
    """Create a local Persian PDF without relying on a browser installation."""
    try:
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.pdfgen import canvas
    except Exception as exc:
        raise RuntimeError(
            "امکان ساخت PDF در این محیط فراهم نیست. وابستگی‌های لازم را نصب کنید."
        ) from exc

    extractor = _ReportTextExtractor()
    try:
        extractor.feed(source.read_text(encoding="utf-8", errors="replace"))
        extractor.close()
    except OSError as exc:
        raise RuntimeError("خواندن محتوای گزارش برای ساخت PDF ممکن نشد: {}".format(exc))
    blocks = extractor.blocks
    if not blocks:
        raise RuntimeError("محتوای قابل چاپی در گزارش پیدا نشد.")

    font_path = None
    if sys.platform.startswith("win"):
        windir = os.environ.get("WINDIR", r"C:\Windows")
        for name in ("tahoma.ttf", "arial.ttf"):
            candidate = Path(windir) / "Fonts" / name
            if candidate.is_file():
                font_path = candidate
                break
    else:
        for candidate in (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
                          Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf")):
            if candidate.is_file():
                font_path = candidate
                break
    if not font_path:
        raise RuntimeError("فونت فارسی مناسب برای ساخت PDF پیدا نشد؛ فونت وزیرمتن یا تاهوما را نصب کنید.")
    try:
        if "RasmePersian" not in pdfmetrics.getRegisteredFontNames():
            pdfmetrics.registerFont(TTFont("RasmePersian", str(font_path)))
    except Exception as exc:
        raise RuntimeError("بارگذاری فونت فارسی برای PDF ناموفق بود: {}".format(exc))

    try:
        from reportlab.lib.pagesizes import A5, landscape, portrait
        from rasme_kasebi_persian.ui.print_preferences import get_print_settings
        print_settings = get_print_settings()
        base_size = A5 if print_settings.get("paper_size") == "A5" else A4
        orientation = str(print_settings.get("orientation") or "auto")
        if orientation == "auto":
            source_text = source.read_text(encoding="utf-8", errors="replace")
            match = re.search(r"@page\s*\{[^}]*size\s*:\s*A[45]\s+(portrait|landscape)", source_text, re.I)
            orientation = match.group(1).lower() if match else "portrait"
        page_size = landscape(base_size) if orientation == "landscape" else portrait(base_size)
        margin = 16 if print_settings.get("margins") == "compact" else 28
    except Exception:
        page_size = A4
        margin = 28
    page_width, page_height = page_size
    usable_width = page_width - 2 * margin
    pdf = canvas.Canvas(str(target), pagesize=page_size, pageCompression=1)
    pdf.setTitle("گزارش رسم کاسبی")
    pdf.setAuthor("گروه تجاری الماس")
    y = page_height - margin
    page_number = 1

    def new_page():
        nonlocal_y = page_height - margin
        pdf.setStrokeColor(colors.HexColor("#D8E1EA"))
        pdf.line(margin, 28, page_width - margin, 28)
        pdf.setFont("RasmePersian", 7)
        pdf.setFillColor(colors.HexColor("#64748B"))
        pdf.drawCentredString(page_width / 2, 16, _rtl_pdf_text("صفحه {}".format(page_number)))
        pdf.showPage()
        return nonlocal_y

    def wrap_text(value, font_size, max_width):
        words = _rtl_pdf_text(value).split()
        lines, current = [], ""
        for word in words:
            candidate = (current + " " + word).strip()
            if current and pdfmetrics.stringWidth(candidate, "RasmePersian", font_size) > max_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        return lines or [""]

    # Branded header
    pdf.setFillColor(colors.HexColor("#173B5E"))
    pdf.roundRect(margin, y - 28, usable_width, 28, 5, fill=1, stroke=0)
    pdf.setFillColor(colors.white)
    pdf.setFont("RasmePersian", 10)
    pdf.drawRightString(page_width - margin - 10, y - 18, _rtl_pdf_text("رسم کاسبی | گزارش رسمی"))
    y -= 45

    for kind, raw_text in blocks:
        if kind == "title":
            font_size, leading, color = 15, 23, colors.HexColor("#173B5E")
            pdf.setFillColor(colors.HexColor("#EAF1F8"))
            pdf.roundRect(margin, y - 30, usable_width, 28, 4, fill=1, stroke=0)
            y -= 3
        elif kind == "heading":
            font_size, leading, color = 10, 17, colors.HexColor("#0F766E")
        elif kind == "row":
            font_size, leading, color = 8, 15, colors.HexColor("#243447")
        else:
            font_size, leading, color = 8.5, 15, colors.HexColor("#243447")
        for line in wrap_text(raw_text, font_size, usable_width - 14):
            if y < margin + leading + 12:
                y = new_page()
                page_number += 1
            pdf.setFont("RasmePersian", font_size)
            pdf.setFillColor(color)
            if kind == "row":
                pdf.setFillColor(colors.HexColor("#F3F6FA"))
                pdf.roundRect(margin, y - 4, usable_width, leading + 1, 2, fill=1, stroke=0)
                pdf.setFillColor(color)
            pdf.drawRightString(page_width - margin - 7, y, line)
            y -= leading
        y -= 4 if kind in ("title", "heading") else 2

    pdf.setStrokeColor(colors.HexColor("#D8E1EA"))
    pdf.line(margin, 28, page_width - margin, 28)
    pdf.setFont("RasmePersian", 7)
    pdf.setFillColor(colors.HexColor("#64748B"))
    pdf.drawCentredString(page_width / 2, 16, _rtl_pdf_text("صفحه {}".format(page_number)))
    pdf.save()
    try:
        with target.open("rb") as stream:
            valid = stream.read(5) == b"%PDF-"
        if not valid or target.stat().st_size < 500:
            raise RuntimeError("خروجی PDF معتبر نیست.")
    except OSError as exc:
        raise RuntimeError("ذخیره فایل PDF ناموفق بود: {}".format(exc))
    return target

def render_html_to_pdf(html_path, pdf_path, timeout=90):
    """Render a branded local HTML report to PDF using an installed Chromium browser.

    Raises a user-readable error if no supported browser is available or if the
    browser does not produce a valid PDF. This avoids silently sending HTML with
    a .pdf extension.
    """
    source = Path(html_path).expanduser().resolve()
    target = Path(pdf_path).expanduser().resolve()
    if source.suffix.lower() not in (".html", ".htm") or not source.is_file():
        raise ValueError("فایل مبدأ گزارش برای تبدیل به PDF معتبر نیست.")
    # HTML reports rendered straight to PDF (rather than opened in the preview
    # window) must use exactly the same saved paper size, margins and A5 fit CSS.
    _apply_saved_print_preferences(source)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        if target.exists():
            target.unlink()
    except OSError:
        raise OSError("فایل PDF قبلی قابل جایگزینی نیست؛ آن را ببندید و دوباره تلاش کنید.")
    def _valid_pdf():
        try:
            with target.open("rb") as stream:
                signature = stream.read(5)
            return signature == b"%PDF-" and target.stat().st_size >= 500
        except OSError:
            return False

    # On Linux/macOS, use WeasyPrint when installed. It exits deterministically
    # in headless service environments where Chromium may wait for desktop DBus.
    # Windows 7 deployments continue to use the installed Chrome/Edge binary.
    weasyprint = shutil.which("weasyprint") if not sys.platform.startswith("win") else None
    if weasyprint:
        try:
            completed = subprocess.run(
                [weasyprint, str(source), str(target)], stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                timeout=max(10, int(timeout)), check=False, close_fds=True,
            )
            if completed.returncode == 0 and _valid_pdf():
                return target
        except (subprocess.TimeoutExpired, OSError):
            pass
        try:
            if target.exists():
                target.unlink()
        except OSError:
            pass

    browser = _find_headless_browser()
    if not browser:
        return _render_html_fallback(source, target)
    with tempfile.TemporaryDirectory(prefix="rasme-bale-pdf-") as profile:
        command = [
            browser, "--headless", "--disable-gpu", "--no-first-run",
            "--no-default-browser-check", "--disable-extensions",
            "--disable-background-networking", "--disable-print-preview",
            "--disable-dev-shm-usage", "--no-pdf-header-footer",
            "--user-data-dir=" + profile, "--print-to-pdf=" + str(target), source.as_uri(),
        ]
        if not sys.platform.startswith("win"):
            command.insert(1, "--no-sandbox")
        process_options = {
            "stdin": subprocess.DEVNULL,
            # Chromium launches renderer/helper processes.  PIPE handles may
            # remain open in those children after the browser exits, which can
            # make communicate()/run() wait indefinitely on some Windows builds.
            # The report path and PDF signature are the reliable success checks.
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "close_fds": not sys.platform.startswith("win"),
        }
        if sys.platform.startswith("win"):
            process_options["creationflags"] = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
            )
        else:
            process_options["start_new_session"] = True
        try:
            process = subprocess.Popen(command, **process_options)
        except OSError:
            return _render_html_fallback(source, target)
        try:
            return_code = process.wait(timeout=max(10, int(timeout)))
        except subprocess.TimeoutExpired:
            # Stop the complete Chromium process tree, not only its parent.
            # On Windows taskkill /T is needed for child renderer processes;
            # POSIX process groups provide the equivalent cleanup elsewhere.
            try:
                if sys.platform.startswith("win"):
                    subprocess.run(
                        ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL, timeout=10, check=False,
                    )
                else:
                    os.killpg(process.pid, signal.SIGKILL)
            except Exception:
                try:
                    process.kill()
                except OSError:
                    pass
            try:
                process.wait(timeout=5)
            except Exception:
                pass
            # A stalled browser should not make document delivery fail when
            # the local ReportLab renderer is available. The fallback creates
            # a valid, simplified PDF from the same report content.
            return _render_html_fallback(source, target)
        if return_code != 0:
            try:
                target.unlink()
            except OSError:
                pass
            return _render_html_fallback(source, target)
    if not _valid_pdf():
        try:
            target.unlink()
        except OSError:
            pass
        return _render_html_fallback(source, target)
    return target
