"""Library-authenticated retrieval of the paywalled remainder: LibKey → ANZCA EZproxy →
publisher, driven in the user's own browser session (Playwright + Chromium).

Per article (grouped by PMID like `bulk`):
  1. https://libkey.io/libraries/<id>/<doi> — LibKey's landing page needs no login and
     exposes "DOWNLOAD PDF" (…/full-text-file) and "ARTICLE LINK" (…/content-location).
  2. Either link redirects through https://login.ezproxy.anzca.edu.au/login?url=… ; with a
     live EZproxy session the browser lands on the proxied publisher page.
  3. The PDF is captured: a direct PDF response or download; else `citation_pdf_url` / a
     PDF anchor on the landing page; else publisher URL templates built from the DOI —
     each fetched through the proxy with the session's cookies and byte-verified (%PDF).
  4. Filed into every target folder under the ledger filename (`filed`, source
     `libkey:<how>`); manifest.csv and the library snapshot are refreshed by the caller.

Credentials are never typed, requested, logged or stored by the pipeline. The EZproxy
session lives in a browser profile outside the repo and outside iCloud. The user either
logs in once in a headed window (`download libkey --login`) or opts in to automatic form
fill by creating their own Keychain item:

    security add-generic-password -s anzca-library -a <college id> -w

Session cookies are re-saved after every run (Playwright storage_state) because Chromium
drops session cookies when it exits.

Etiquette: one article at a time, a pause between articles, a per-run cap, and no attempt
to pass a CAPTCHA or anti-bot page — that article simply stays `manual`. Playwright is an
optional dependency imported lazily; every other command stays stdlib-only.
"""

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse

from .oa import is_pdf

DEFAULTS = {
    "libkey_url": "https://libkey.io/libraries/{library_id}/{doi}",
    "ezproxy_login": "https://login.ezproxy.anzca.edu.au/login",
    "ezproxy_host_suffix": "ezproxy.anzca.edu.au",
    "profile_dir": "~/Library/Application Support/AnaestheticResearch/browser",
    "keychain_service": "anzca-library",
    "delay_seconds": 10,
    "batch_limit": 25,
    "retry_after_days": 7,
    "page_timeout_seconds": 45,
    "login_wait_seconds": 300,
    "user_agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36"),
}

PII_RE = re.compile(r"S\d{15}[\dX]")  # Elsevier PII: S + 15 digits + check digit
ANTI_BOT_MARKERS = ("just a moment", "attention required", "access denied", "captcha",
                    "verify you are human", "unusual traffic")

PDF_LINKS_JS = r"""() => {
  const out = [];
  const m = document.querySelector('meta[name="citation_pdf_url"]');
  if (m && m.content) out.push(['citation_pdf_url', m.content]);
  for (const a of document.querySelectorAll('a[href]')) {
    const t = (a.innerText || a.getAttribute('aria-label') || a.title || '').trim().replace(/\s+/g, ' ');
    const h = a.href || '';
    if (!/^https?:/i.test(h)) continue;
    if (/\.pdf(\?|$)|\/pdf\/|pdfdirect|pdfft|downloadpdf|\/epdf\/|\/doi\/pdf/i.test(h) ||
        /^(download\s+)?pdf$|download pdf|view pdf|full text pdf|pdf download/i.test(t))
      out.push([t.slice(0, 60), h]);
  }
  return out;
}"""


class LibraryAccessError(RuntimeError):
    """Base for conditions that stop the run (not per-article failures)."""


class NeedsLogin(LibraryAccessError):
    pass


class LoginFailed(LibraryAccessError):
    pass


class PlaywrightMissing(LibraryAccessError):
    pass


def _log(msg):
    sys.stderr.write(msg.rstrip("\n") + "\n")


def settings(cfg):
    """DEFAULTS overlaid with config/pipeline.json → library_access."""
    s = dict(DEFAULTS)
    s.update(getattr(cfg, "library_access", None) or {})
    return s


# ------------------------------------------------------------------ pure helpers

def libkey_url(cfg, doi):
    return settings(cfg)["libkey_url"].format(library_id=cfg.libkey_library_id, doi=doi)


def proxied(cfg, url):
    """Route any publisher URL through the EZproxy login gate (a live session passes straight
    through). EZproxy takes a percent-encoded target only as `qurl=`; `url=` must be literal."""
    return settings(cfg)["ezproxy_login"] + "?qurl=" + urllib.parse.quote(url, safe="")


def unproxied_host(cfg, host):
    """'www-clinicalkey-com-au.ezproxy.anzca.edu.au' → 'www.clinicalkey.com.au' (EZproxy hostname rewriting)."""
    suffix = "." + settings(cfg)["ezproxy_host_suffix"].lower()
    host = (host or "").lower()
    if not host.endswith(suffix):
        return host
    return host[:-len(suffix)].replace("-", ".")


def proxy_host_url(cfg, url):
    """Rewrite a publisher URL straight onto its EZproxy hostname (dots → dashes), for
    platforms whose proxied host we know the session already trusts."""
    u = urllib.parse.urlsplit(url)
    host = u.netloc.lower().replace(".", "-") + "." + settings(cfg)["ezproxy_host_suffix"]
    return urllib.parse.urlunsplit(("https", host, u.path, u.query, u.fragment))


def clinicalkey_urls(pii):
    """(content page, watermarked PDF) on ClinicalKey AU for an Elsevier PII."""
    if not pii:
        return None, None
    return (f"https://www.clinicalkey.com.au/#!/content/playContent/1-s2.0-{pii}",
            f"https://www.clinicalkey.com.au/service/content/pdf/watermarked/1-s2.0-{pii}.pdf?locale=en_AU&searchIndex=")


def viewer_file_urls(frame_urls):
    """PDF URLs carried by embedded viewers: `…/viewer.html?file=<pdf url>` or a frame that
    is itself a PDF."""
    out = []
    for u in frame_urls:
        if not u or u == "about:blank":
            continue
        q = urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)
        for f in q.get("file", []):
            if f.startswith("http") and f not in out:
                out.append(f)
        if re.search(r"\.pdf(\?|$)|application-pdf", u, re.I) and "viewer.html" not in u and u not in out:
            out.append(u)
    return out


def proxied_like(cfg, landing_url, url):
    """Rewrite `url` onto the proxied host the browser is already on, when it is the same
    publisher host; otherwise route it through the login gate."""
    land = urllib.parse.urlsplit(landing_url or "")
    tgt = urllib.parse.urlsplit(url)
    if is_proxied_host(cfg, landing_url) and unproxied_host(cfg, land.netloc) == tgt.netloc.lower():
        return urllib.parse.urlunsplit((land.scheme, land.netloc, tgt.path, tgt.query, tgt.fragment))
    return proxied(cfg, url)


def is_login_url(cfg, url):
    login = urllib.parse.urlsplit(settings(cfg)["ezproxy_login"])
    u = urllib.parse.urlsplit(url or "")
    return u.netloc.lower() == login.netloc.lower() and u.path.startswith(login.path)


def is_proxied_host(cfg, url):
    suffix = settings(cfg)["ezproxy_host_suffix"].lower()
    host = urllib.parse.urlsplit(url or "").netloc.lower()
    return host.endswith(suffix) and not is_login_url(cfg, url)


def pii_from_url(url):
    m = PII_RE.search((url or "").replace("-", "").replace("%2D", ""))
    return m.group() if m else None


def publisher_pdf_urls(doi, landing_url=""):
    """Unproxied PDF URL templates by DOI prefix, best first. Fetched through `proxied()`."""
    doi = (doi or "").strip()
    if not doi:
        return []
    prefix = doi.split("/", 1)[0]
    out = []
    if prefix in ("10.1111", "10.1002"):
        out.append(f"https://onlinelibrary.wiley.com/doi/pdfdirect/{doi}?download=true")
        out.append(f"https://onlinelibrary.wiley.com/doi/pdf/{doi}")
    elif prefix == "10.1177":
        out.append(f"https://journals.sagepub.com/doi/pdf/{doi}?download=true")
    elif prefix == "10.1007":
        out.append(f"https://link.springer.com/content/pdf/{doi}.pdf")
    elif prefix in ("10.1016", "10.1053", "10.1067"):
        # ScienceDirect refuses automated PDF delivery, so no template for it; on ClinicalKey
        # the watermarked PDF by PII is reliable (fetch_one also re-routes SD landings there).
        pii = pii_from_url(landing_url)
        if pii and "clinicalkey" in (landing_url or "").lower():
            out.append(clinicalkey_urls(pii)[1])
    elif prefix == "10.1097":
        pass  # LWW: the PDF link is only on the landing page (anchor scan)
    return out


def rank_pdf_links(links):
    """[(label, href)] from the page → best first, deduplicated."""
    def score(item):
        label, href = item
        h, t = href.lower(), label.lower()
        if label == "citation_pdf_url":
            return 0
        if any(k in h for k in ("pdfdirect", "pdfft", "downloadpdf", "download=true")):
            return 1
        if h.endswith(".pdf") or "/pdf/" in h or "/doi/pdf" in h:
            return 2
        if "epdf" in h:
            return 4
        return 3 if "pdf" in t else 5
    seen, out = set(), []
    for item in sorted(links, key=score):
        if item[1] not in seen:
            seen.add(item[1])
            out.append(item)
    return out


def own_links(links, doi, pii=None):
    """Keep the page's PDF links that belong to this article, best first. A publisher page
    lists a PDF link for every reference too: links that name another article's PII or
    DOI are dropped; links naming ours come first; anonymous links stay last."""
    doi_l = (doi or "").lower()
    pii_l = (pii or "").lower()
    own, anon = [], []
    for label, href in links:
        h = href.lower()
        other_pii = PII_RE.search(urllib.parse.unquote(href).replace("-", "")) if pii_l else None
        if pii_l and pii_l in h.replace("-", ""):
            own.append((label, href))
        elif doi_l and (doi_l in urllib.parse.unquote(h)):
            own.append((label, href))
        elif other_pii and other_pii.group().lower() != pii_l:
            continue
        elif "/pii/" in h or "/doi/" in h:
            continue  # names some article, and it is not ours
        else:
            anon.append((label, href))
    return own + anon


def verify_blob(blob, doi):
    """(ok, note): a PDF whose embedded DOIs are all someone else's is the wrong article."""
    from .filer import dois_in, norm_doi
    if not doi:
        return True, ""
    want = norm_doi(doi)
    if want.encode("latin-1", "ignore") in blob.lower():
        return True, ""  # exact DOI text present (the regex may glue trailing URL parts on)
    meta = dois_in(blob[:200000])
    if not meta:
        return True, "doi not embedded in pdf"
    return False, f"pdf names other DOIs ({meta[0][:60]}…) and not {want}"


def recently_tried(row, days, now=None):
    """True if this row's last libkey attempt is younger than `days` (skip unless --retry)."""
    import datetime
    info = row.get("libkey") or {}
    ts = info.get("tried_at")
    if not ts or days <= 0:
        return False
    try:
        t = datetime.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (ValueError, TypeError):
        return False
    now = now or datetime.datetime.now(datetime.timezone.utc)
    return (now - t).days < days


def looks_anti_bot(title, text):
    blob = f"{title or ''} {text or ''}".lower()[:2000]
    return any(m in blob for m in ANTI_BOT_MARKERS)


def keychain_credentials(service):
    """(user, password) from the user's own macOS Keychain item, or None. Never logged."""
    if sys.platform != "darwin" or not service:
        return None
    try:
        meta = subprocess.run(["security", "find-generic-password", "-s", service],
                              capture_output=True, text=True, timeout=20)
        if meta.returncode != 0:
            return None
        m = re.search(r'"acct"<blob>="([^"]*)"', meta.stdout)
        pw = subprocess.run(["security", "find-generic-password", "-s", service, "-w"],
                            capture_output=True, text=True, timeout=20)
        if not m or pw.returncode != 0 or not pw.stdout.strip():
            return None
        return m.group(1), pw.stdout.rstrip("\n")
    except (OSError, subprocess.SubprocessError):
        return None


# ------------------------------------------------------------------ the browser session

class BrowserSession:
    """A persistent Chromium profile that holds the EZproxy session. Context-manager."""

    def __init__(self, cfg, headed=False, log=_log):
        self.cfg = cfg
        self.s = settings(cfg)
        self.headed = headed
        self.log = log
        self.profile = os.path.expanduser(self.s["profile_dir"])
        self.state_file = os.path.join(self.profile, "storage_state.json")
        self._pw = self.ctx = self.page = None
        self._downloads = []

    # -- lifecycle
    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise PlaywrightMissing(
                "Playwright is not installed. Run:\n"
                "  pip3 install --user playwright && python3 -m playwright install chromium")
        os.makedirs(os.path.join(self.profile, "Default"), exist_ok=True)
        prefs = os.path.join(self.profile, "Default", "Preferences")
        if not os.path.exists(prefs):
            with open(prefs, "w", encoding="utf-8") as fh:
                json.dump({"plugins": {"always_open_pdf_externally": True},
                           "download": {"prompt_for_download": False}}, fh)
        self._pw = sync_playwright().start()
        try:
            self.ctx = self._pw.chromium.launch_persistent_context(
                self.profile, channel="chromium", headless=not self.headed, accept_downloads=True,
                user_agent=self.s["user_agent"], viewport={"width": 1280, "height": 900})
        except Exception as e:  # noqa: BLE001
            self._pw.stop()
            raise PlaywrightMissing(f"could not launch Chromium ({str(e).splitlines()[0][:160]}). "
                                    "Run: python3 -m playwright install chromium")
        try:
            self._restore_cookies()
            self.page = self.ctx.pages[0] if self.ctx.pages else self.ctx.new_page()
            self.page.on("download", lambda d: self._downloads.append(d))
        except Exception:
            self.__exit__(None, None, None)
            raise
        return self

    def __exit__(self, *exc):
        try:
            if self.ctx is not None:
                self._save_cookies()
        finally:
            try:
                if self.ctx is not None:
                    self.ctx.close()
            finally:
                self.ctx = None
                if self._pw is not None:
                    self._pw.stop()
                    self._pw = None
        return False

    def _restore_cookies(self):
        try:
            with open(self.state_file, encoding="utf-8") as fh:
                cookies = json.load(fh).get("cookies") or []
            if cookies:
                self.ctx.add_cookies(cookies)
        except (OSError, ValueError):
            pass
        except Exception as e:  # noqa: BLE001 — a stale cookie must never abort the run
            self.log(f"[libkey] ignoring saved cookies: {str(e)[:120]}")

    def _save_cookies(self):
        try:
            state = self.ctx.storage_state()
            tmp = self.state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"cookies": state.get("cookies", [])}, fh)
            os.replace(tmp, self.state_file)
            try:
                os.chmod(self.state_file, 0o600)
            except OSError:
                pass
        except Exception as e:  # noqa: BLE001
            self.log(f"[libkey] could not save session cookies: {str(e)[:120]}")

    def has_session_cookie(self):
        """EZproxy sets `ezproxy` (+ `ezproxyl`/`ezproxyn`) on the institution's parent domain."""
        return any((c.get("name") or "").lower().startswith("ezproxy") for c in self.ctx.cookies())

    # -- navigation
    def _take_download(self):
        """Bytes of the most recent download event, if any (consumed)."""
        while self._downloads:
            d = self._downloads.pop()
            try:
                with open(d.path(), "rb") as fh:
                    blob = fh.read()
                if is_pdf(blob):
                    return blob
            except Exception:  # noqa: BLE001
                continue
        return None

    def settle(self, quiet=2.5, timeout=None):
        """Wait until the URL stops changing and the document is complete (client-side redirects)."""
        timeout = timeout or self.s["page_timeout_seconds"]
        deadline = time.time() + timeout
        last, since = self.page.url, time.time()
        while time.time() < deadline:
            if self._downloads:
                return
            time.sleep(0.4)
            url = self.page.url
            if url != last:
                last, since = url, time.time()
                continue
            try:
                ready = self.page.evaluate("document.readyState")
            except Exception:  # noqa: BLE001 — mid-navigation
                since = time.time()
                continue
            if ready == "complete" and time.time() - since >= quiet:
                return

    def navigate(self, url):
        """Go to url and follow it to rest. Returns PDF bytes if the chain ended in a PDF, else None."""
        self._downloads.clear()
        try:
            resp = self.page.goto(url, wait_until="load", timeout=self.s["page_timeout_seconds"] * 1000)
        except Exception as e:  # noqa: BLE001
            msg = str(e)
            if "Download is starting" in msg or "ERR_ABORTED" in msg:
                for _ in range(40):
                    blob = self._take_download()
                    if blob:
                        return blob
                    time.sleep(0.5)
                return None
            self.log(f"    goto failed: {msg.splitlines()[0][:140]}")
            return None
        self.settle()
        blob = self._take_download()
        if blob:
            return blob
        if "libkey.io" in self.page.url and "locating" in self.page_text(300).lower():
            # LibKey's "Locating Article…" hands the PDF over as a download a few seconds later.
            deadline = time.time() + 25
            while time.time() < deadline and "libkey.io" in self.page.url:
                time.sleep(0.5)
                blob = self._take_download()
                if blob:
                    return blob
            if "libkey.io" not in self.page.url:
                self.settle()
                blob = self._take_download()
                if blob:
                    return blob
        if resp is not None and "application/pdf" in (resp.headers.get("content-type") or ""):
            try:
                body = resp.body()
                if is_pdf(body):
                    return body
            except Exception:  # noqa: BLE001
                pass
        if re.search(r"pdf", url, re.I):
            # Some platforms (LWW) answer a PDF URL with a page that starts the download
            # itself a few seconds later.
            deadline = time.time() + 10
            while time.time() < deadline:
                time.sleep(0.5)
                blob = self._take_download()
                if blob:
                    return blob
        return None

    def fetch_bytes(self, url):
        """GET through the context's cookie jar (redirects followed); PDF bytes or None."""
        try:
            r = self.ctx.request.get(url, headers={"Accept": "application/pdf,*/*"},
                                     timeout=self.s["page_timeout_seconds"] * 1000, max_redirects=15)
            body = r.body()
        except Exception as e:  # noqa: BLE001
            self.log(f"    fetch failed: {str(e).splitlines()[0][:120]}")
            return None
        return body if is_pdf(body) else None

    def click_for_download(self, href, timeout=45):
        """Click the page's own anchor for `href` (some sites start the PDF download from a
        click handler, not from the link target) and wait for a download or a PDF popup."""
        popups = []
        handler = lambda p: popups.append(p)  # noqa: E731
        self.ctx.on("page", handler)
        try:
            loc = self.page.locator(f'a[href="{href}"]')
            if loc.count() == 0:
                return None
            self._downloads.clear()
            try:
                loc.first.click(timeout=10000)
            except Exception:  # noqa: BLE001
                return None
            deadline = time.time() + timeout
            while time.time() < deadline:
                time.sleep(0.5)
                blob = self._take_download()
                if blob:
                    return blob
                for p in popups:
                    try:
                        if "pdf" in p.url.lower():
                            blob = self.fetch_bytes(p.url)
                            if blob:
                                return blob
                    except Exception:  # noqa: BLE001
                        pass
            return None
        finally:
            try:
                self.ctx.remove_listener("page", handler)
            except Exception:  # noqa: BLE001
                pass
            for p in popups:
                try:
                    p.close()
                except Exception:  # noqa: BLE001
                    pass

    def page_text(self, limit=3000):
        try:
            return " ".join(self.page.inner_text("body").split())[:limit]
        except Exception:  # noqa: BLE001
            return ""

    def page_title(self):
        try:
            return self.page.title()
        except Exception:  # noqa: BLE001
            return ""

    def links(self):
        try:
            return self.page.eval_on_selector_all(
                "a[href]", "els => els.map(e => [(e.innerText || '').trim().slice(0, 80), e.href])")
        except Exception:  # noqa: BLE001
            return []

    def pdf_links(self):
        try:
            return rank_pdf_links(self.page.evaluate(PDF_LINKS_JS))
        except Exception:  # noqa: BLE001
            return []

    def frame_pdf_urls(self):
        """PDFs embedded through a viewer iframe/embed/object (Ovid and friends)."""
        urls = []
        try:
            urls += [f.url for f in self.page.frames]
            urls += self.page.eval_on_selector_all("iframe, embed, object",
                                                   "els => els.map(e => e.src || e.data || '')")
        except Exception:  # noqa: BLE001
            pass
        return viewer_file_urls(urls)

    def wait_for_pdf_links(self, timeout=15):
        """Single-page apps (ClinicalKey, Ovid) render their PDF controls after load."""
        deadline = time.time() + timeout
        while True:
            links, frames = self.pdf_links(), self.frame_pdf_urls()
            if links or frames or time.time() >= deadline:
                return links, frames
            time.sleep(0.7)

    # -- login
    def at_login_page(self):
        """The EZproxy form is present. URL alone is not enough: a login POSTed without a
        target URL renders the database menu while the address stays at /login."""
        url = self.page.url
        if not is_login_url(self.cfg, url):
            return False  # a proxied publisher page may carry its own sign-in box; that is not the gate
        try:
            return self.page.locator('input[type="password"]').count() > 0
        except Exception:  # noqa: BLE001 — mid-navigation: the bare form URL counts
            return True

    def ensure_logged_in(self):
        """If the page is the EZproxy login form: fill from Keychain, else wait for the user (headed),
        else raise NeedsLogin. Returns True if a login happened."""
        if not self.at_login_page():
            return False
        creds = keychain_credentials(self.s["keychain_service"])
        if creds:
            user, password = creds
            self.log("[libkey] EZproxy login form — filling from the Keychain item "
                     f"'{self.s['keychain_service']}' (account {user})")
            try:
                self.page.fill('input[name="user"]', user)
                self.page.fill('input[name="pass"]', password)
                self.page.click('input[type="submit"], button[type="submit"]')
            except Exception as e:  # noqa: BLE001
                raise LoginFailed(f"could not fill the EZproxy login form: {str(e)[:120]}")
            finally:
                password = None  # noqa: F841 — drop the reference as soon as it is used
            self.settle()
            if self.at_login_page():
                raise LoginFailed("EZproxy rejected the Keychain credentials (still on the login page). "
                                  "Check the item with: security find-generic-password -s "
                                  f"{self.s['keychain_service']}")
            return True
        if self.headed:
            wait = int(self.s["login_wait_seconds"])
            self.log(f"[libkey] Log in to the ANZCA library in the browser window (waiting up to {wait}s)…")
            deadline = time.time() + wait
            while time.time() < deadline:
                time.sleep(1.0)
                if not self.at_login_page():
                    self.settle()
                    self.log("[libkey] logged in — session cookies will be saved for future runs")
                    return True
            raise NeedsLogin("timed out waiting for the login")
        raise NeedsLogin(
            "the ANZCA library session has expired or was never created. Either run\n"
            "  python3 -m pipeline download libkey --login\n"
            "(a browser window opens; log in once) or create a Keychain item so runs are unattended:\n"
            f"  security add-generic-password -s {self.s['keychain_service']} -a <college id> -w")


# ------------------------------------------------------------------ one article

def _libkey_buttons(links):
    """('full-text-file' | 'content-location') → href, from LibKey's landing page anchors."""
    out = {}
    for _label, href in links:
        for kind in ("full-text-file", "content-location"):
            if href.rstrip("/").endswith("/" + kind) and kind not in out:
                out[kind] = href
    return out


def _wait_for_buttons(session, timeout):
    """LibKey renders its buttons after its API calls; poll until they appear, the page
    redirects away, or a download starts."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        if session._downloads or "libkey.io" not in session.page.url:
            return {}
        buttons = _libkey_buttons(session.links())
        if buttons:
            return buttons
        text = session.page_text(300).lower()
        if "not available" in text or "no full text" in text or "unable to" in text:
            return {}
        time.sleep(0.5)
    return _libkey_buttons(session.links())


def _harvest_page(session, cfg, doi, pii, landing, rejected, extra=()):
    """On a publisher page: its own PDF links, embedded-viewer PDFs, then URL templates.
    Every capture is DOI-verified; wrong-article PDFs are noted in `rejected`."""
    links, frames = session.wait_for_pdf_links()
    for label, purl in own_links(links, doi, pii)[:4]:
        blob = session.fetch_bytes(purl)
        if not blob:
            blob = session.click_for_download(purl) if landing and session.page.url == landing else None
        if not blob:
            blob = session.navigate(purl)
        if blob:
            ok, why = verify_blob(blob, doi)
            if ok:
                return blob, "libkey:page-link", (label + ("; " + why if why else ""))[:80]
            rejected.append(why)
    for furl in frames[:3]:
        blob = session.fetch_bytes(furl)
        if blob:
            ok, why = verify_blob(blob, doi)
            if ok:
                return blob, "libkey:viewer", ("embedded viewer" + ("; " + why if why else ""))[:80]
            rejected.append(why)
    for turl in list(extra) + publisher_pdf_urls(doi, landing):
        purl = proxied_like(cfg, landing, turl)
        blob = session.fetch_bytes(purl) or session.navigate(purl)
        if blob:
            ok, why = verify_blob(blob, doi)
            if ok:
                return blob, "libkey:template", turl.split("?")[0][:80]
            rejected.append(why)
    return None, "", ""


def fetch_one(session, cfg, rec):
    """(pdf_bytes_or_None, how, note) for one ledger record via LibKey + the library proxy."""
    doi = (rec.get("doi") or "").strip()
    if not doi:
        return None, "", "no DOI"
    oa_url = (rec.get("oa") or {}).get("pdf_url") or ""
    if oa_url:
        # Flagged open access but the plain waterfall failed (usually a publisher that
        # wants a real browser): one direct try with the browser's cookie jar, no proxy.
        blob = session.fetch_bytes(oa_url)
        if blob:
            return blob, "browser:oa", oa_url.split("?")[0][:80]
    landing = libkey_url(cfg, doi)
    blob = session.navigate(landing)
    if blob:
        return blob, "libkey:direct", ""
    buttons = _wait_for_buttons(session, settings(cfg)["page_timeout_seconds"] / 2)
    if not buttons:
        blob = session._take_download()
        if blob:
            return blob, "libkey:direct", ""
        text = session.page_text(400)
        if looks_anti_bot(session.page_title(), text):
            return None, "", "anti-bot page at LibKey; left for the browser"
        if "libkey.io" not in session.page.url:
            session.ensure_logged_in()
            buttons = {"content-location": session.page.url}
        else:
            # LibKey knows no holding, but the proxy may still have a rule for the
            # publisher (its menu lists more platforms than LibKey indexes): follow the
            # DOI itself through the proxy.
            buttons = {"doi-via-proxy": proxied(cfg, "https://doi.org/" + doi)}
    tried_login = False
    last_landing = ""
    pii = None
    rejected = []
    for kind in ("full-text-file", "content-location", "doi-via-proxy"):
        href = buttons.get(kind)
        if not href:
            continue
        blob = session.navigate(href)
        if blob:
            return blob, f"libkey:{kind}", ""
        if "libkey.io" in session.page.url:
            # LibKey never handed over to the publisher (slow or broken resolver hop):
            # give it a little longer, then fall back to the DOI through the proxy.
            deadline = time.time() + 20
            while time.time() < deadline and "libkey.io" in session.page.url:
                time.sleep(0.5)
                blob = session._take_download()
                if blob:
                    return blob, f"libkey:{kind}", "late download"
            if "libkey.io" in session.page.url:
                buttons.setdefault("doi-via-proxy", proxied(cfg, "https://doi.org/" + doi))
                continue
            session.settle()
        if session.ensure_logged_in():
            tried_login = True
            blob = session._take_download()
            if blob:
                return blob, f"libkey:{kind}", "after login"
        if is_login_url(cfg, session.page.url):
            return None, "", "still at the EZproxy gate after login"
        title, text = session.page_title(), session.page_text(600)
        if looks_anti_bot(title, text) and not is_proxied_host(cfg, session.page.url) \
                and "libkey.io" not in session.page.url:
            # LibKey sent us to the bare publisher site and it challenged the browser; the
            # same page through the library proxy is normally served without a challenge.
            blob = session.navigate(proxied(cfg, session.page.url))
            if blob:
                return blob, f"libkey:{kind}", "via proxy after challenge"
            title, text = session.page_title(), session.page_text(600)
        if looks_anti_bot(title, text):
            return None, "", f"anti-bot page on {urllib.parse.urlsplit(session.page.url).netloc}; left for the browser"
        if "/menu" in session.page.url and urllib.parse.urlsplit(session.page.url).netloc \
                == urllib.parse.urlsplit(settings(cfg)["ezproxy_login"]).netloc:
            return None, "", "EZproxy has no rule for this publisher (menu page)"
        last_landing = session.page.url
        pii = pii or pii_from_url(last_landing)
        blob, how, note = _harvest_page(session, cfg, doi, pii, last_landing, rejected)
        if blob:
            return blob, how, note
        blob = session._take_download()
        if blob and verify_blob(blob, doi)[0]:
            return blob, f"libkey:{kind}", "late download"
    # Elsevier: ScienceDirect challenges the browser on its PDF path; ClinicalKey (the
    # library's other Elsevier platform) serves the same article by PII without fuss.
    if pii and doi.split("/", 1)[0] in ("10.1016", "10.1053", "10.1067") \
            and "clinicalkey" not in unproxied_host(cfg, urllib.parse.urlsplit(last_landing).netloc):
        page_url, pdf_url = clinicalkey_urls(pii)
        session.navigate(proxy_host_url(cfg, page_url))
        if not is_login_url(cfg, session.page.url):
            blob, how, note = _harvest_page(session, cfg, doi, pii, session.page.url, rejected,
                                            extra=[pdf_url])
            if blob:
                return blob, how.replace("libkey:", "clinicalkey:"), note
    if rejected:
        return None, "", f"only wrong-article PDFs captured on {urllib.parse.urlsplit(last_landing).netloc}: {rejected[0]}"[:200]
    if "sciencedirect" in unproxied_host(cfg, urllib.parse.urlsplit(last_landing).netloc):
        return None, "", ("ScienceDirect refuses automated PDF delivery and the title is not on ClinicalKey; "
                          "download it in your browser (download list, then sweep)")
    where = urllib.parse.urlsplit(last_landing).netloc or "LibKey"
    via = "; LibKey had no route, DOI followed through the proxy" if "doi-via-proxy" in buttons else ""
    return None, "", f"no PDF captured (landed on {where}{'; logged in' if tried_login else ''}{via})"
