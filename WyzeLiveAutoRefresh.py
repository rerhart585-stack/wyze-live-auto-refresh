# =============================================================================
# Script Name: WyzeLiveAutoRefresh.py
# Purpose: Detect offline Wyze cameras and frozen on-picture timestamps.
# All adjustable settings are in WyzeLiveAutoRefresh.json beside this script.
# Python 3.8+, Selenium 4, OpenCV, numpy, pytesseract
# =============================================================================
import os
os.environ["OMP_THREAD_LIMIT"] = "1"
from concurrent.futures import ThreadPoolExecutor
import base64
import json
import logging
import re
import time
from datetime import datetime
from pathlib import Path

import cv2
import numpy as np
import pytesseract
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.common.action_chains import ActionChains
from selenium.common.exceptions import TimeoutException, WebDriverException

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / 'WyzeLiveAutoRefresh.json'


def load_config():
    try:
        with CONFIG_PATH.open('r', encoding='utf-8') as f:
            cfg = json.load(f)
    except FileNotFoundError:
        raise SystemExit('Configuration file not found: {}'.format(CONFIG_PATH))
    except json.JSONDecodeError as exc:
        raise SystemExit('Invalid JSON configuration: {}'.format(exc))
    required = ('url', 'check_seconds', 'frozen_seconds', 'recovery_seconds', 'status_seconds',
                'tile_retry_seconds', 'window', 'chrome', 'tesseract_path',
                'grid', 'error_phrases', 'ocr', 'html', 'logs',
                'auth_callback_fragment')
    missing = [key for key in required if key not in cfg]
    if missing:
        raise SystemExit('Missing configuration keys: {}'.format(', '.join(missing)))
    cfg['grid'].setdefault('names', [])
    cfg['grid'].setdefault('camera_card_selector', '')
    cfg['grid'].setdefault('camera_name_selector', '')
    cfg.setdefault('authentication', {})
    auth = cfg['authentication']
    auth.setdefault('portal_login_text', 'Log in Wyze Web Portal')
    auth.setdefault('email', '')
    auth.setdefault('password', '')
    auth.setdefault('login_url_fragment', 'auth.wyze.com/login')
    auth.setdefault('max_attempts', 2)
    auth.setdefault('login_timeout_seconds', 45)
    auth.setdefault('restart_delay_seconds', 10)
    auth.setdefault('retry_cooldown_seconds', 300)
    auth.setdefault('email_selector', 'input[type="email"]')
    auth.setdefault('password_selector', 'input[type="password"]')
    auth.setdefault('submit_selector', 'button[type="submit"]')
    pixels = cfg.setdefault('timestamp_pixels', {})
    defaults = {'crop_top': 0.90,
                'crop_left': 0.55,
                'crop_bottom': 1.0, 'crop_right': 1.0,
                'pixel_threshold': 15, 'min_changed_fraction': 0.001,
                'bright_threshold': 180, 'bright_only': False,
                'save_debug_crops': False}
    for key, value in defaults.items():
        pixels.setdefault(key, value)
    if not (0 <= pixels['crop_top'] < pixels['crop_bottom'] <= 1 and
            0 <= pixels['crop_left'] < pixels['crop_right'] <= 1):
        raise SystemExit('Invalid timestamp crop coordinates')
    sidebar = cfg.setdefault('sidebar', {})
    sidebar.setdefault('enabled', True)
    sidebar.setdefault('match_threshold', 0.88)
    sidebar.setdefault('settle_seconds', 2)
    cfg.setdefault('blank_screen', {})
    for k, v in {'seconds':30,'white_threshold':245,'black_threshold':10,'fraction':0.95}.items():
        cfg['blank_screen'].setdefault(k,v)
    cfg.setdefault('max_tile_retries',2)
    cfg.setdefault('max_page_reloads',3)
    ocr = cfg['ocr']
    for k, v in {'enabled': True, 'timeout_seconds': 5, 'retry_seconds': 30,
                 'max_consecutive_failures': 3, 'cooldown_seconds': 120,
                 'page_segmentation_mode': 6, 'language': 'eng',
                 'tile_scale': 1.5, 'max_image_width': 640}.items():
        ocr.setdefault(k, v)
    return cfg


CFG = load_config()
logging.basicConfig(filename=str(BASE_DIR / CFG['logs']['monitor']),
                    level=logging.INFO,
                    format='%(asctime)s %(levelname)s %(message)s')
pytesseract.pytesseract.tesseract_cmd = CFG['tesseract_path']
ERROR_PHRASES = tuple(dict.fromkeys(['device is offline', 'offline', 'web connection failed'] + [re.sub(r'\s+', ' ', p).lower().strip() for p in CFG['error_phrases'] if p.strip()]))


def log(message):
    print('[{}] {}'.format(datetime.now().strftime('%H:%M:%S'), message), flush=True)
    logging.info(message)


def append_log(name, message):
    with (BASE_DIR / name).open('a', encoding='utf-8') as f:
        f.write(message + '\n')


def create_browser():
    options = Options()
    options.add_argument('--log-level={}'.format(CFG['chrome']['log_level']))
    options.add_argument('--user-data-dir={}'.format(CFG['chrome']['profile_path']))
    options.add_argument('--profile-directory={}'.format(CFG['chrome']['profile_directory']))
    options.set_capability('goog:loggingPrefs', {'browser': 'ALL'})
    browser = webdriver.Chrome(options=options)
    browser.set_window_size(CFG['window']['width'], CFG['window']['height'])
    browser.set_page_load_timeout(CFG['window']['page_load_timeout'])
    browser.get(CFG['url'])
    return browser


def portal_login_button(browser):
    """Find the visible portal login control by its displayed text."""
    expected = ' '.join(CFG['authentication']['portal_login_text'].split()).casefold()
    for element in browser.find_elements(By.CSS_SELECTOR, 'a, button, [role="button"], [role="link"]'):
        try:
            if (element.is_displayed() and element.is_enabled() and
                    ' '.join(element.text.split()).casefold() == expected):
                return element
        except WebDriverException:
            continue
    return None


def auth_page_state(browser):
    """Classify the visible Wyze page without OCR or reliance on a single URL."""
    auth = CFG['authentication']
    url = browser.current_url.lower()
    if auth['login_url_fragment'].lower() in url or 'auth.wyze.com/login' in url:
        return 'login', url
    try:
        fields = browser.find_elements(By.CSS_SELECTOR, auth['password_selector'])
        if any(el.is_displayed() for el in fields):
            return 'login', url
        if portal_login_button(browser) is not None:
            return 'portal', url
        body = browser.find_element(By.TAG_NAME, 'body').text.lower()[:3000]
        if 'welcome back, log in' in body or ('forgot password?' in body and 'log in' in body):
            return 'login', url
    except WebDriverException:
        pass
    if 'auth.wyze.com' in url:
        return 'auth_pending', url
    return ('dashboard_url' if '/home' in url and 'my.wyze.com' in url else 'other'), url


def on_login_page(browser):
    return auth_page_state(browser)[0] == 'login'


def login_if_needed(browser):
    """Fill the *visible* Wyze form, using Tab to move between fields."""
    auth = CFG['authentication']
    if auth_page_state(browser)[0] == 'portal':
        try:
            log('PORTAL DETECTED: clicking Log in Wyze Web Portal')
            button = WebDriverWait(browser, 10).until(portal_login_button)
            button.click()
            WebDriverWait(browser, auth['login_timeout_seconds']).until(
                lambda d: on_login_page(d) or (
                    auth_page_state(d)[0] == 'dashboard_url' and
                    '/home' in d.current_url.lower()))
            log('PORTAL LOGIN: navigation completed')
        except (TimeoutException, WebDriverException) as exc:
            log('PORTAL LOGIN ERROR: {}'.format(type(exc).__name__))
            return False
    if not on_login_page(browser):
        return auth_page_state(browser)[0] == 'dashboard_url'
    if not auth['email'] or not auth['password']:
        log('LOGIN ERROR: Add authentication.email and authentication.password to JSON')
        return False
    try:
        log('LOGIN FORM: waiting for visible email and password inputs')
        def visible_field(driver, selector):
            return next((e for e in driver.find_elements(By.CSS_SELECTOR, selector)
                         if e.is_displayed() and e.is_enabled()), False)

        email = WebDriverWait(browser, 20).until(
            lambda d: visible_field(d, auth['email_selector']) or
            visible_field(d, 'input[autocomplete="username"], input[name="email"], input[placeholder*="Email"]'))
        password = WebDriverWait(browser, 20).until(
            lambda d: visible_field(d, auth['password_selector']))

        # Click email, type it, press Tab, then type password in the focused field.
        # If the website's tab order changes, fall back to the known password element.
        email.click()
        email.send_keys(Keys.CONTROL, 'a')
        email.send_keys(auth['email'])
        log('LOGIN FORM: email entered')
        email.send_keys(Keys.TAB)
        focused_is_password = browser.execute_script(
            'return document.activeElement === arguments[0]', password)
        if focused_is_password:
            password.send_keys(auth['password'])
        else:
            log('LOGIN FORM: Tab did not focus password; selecting password directly')
            password.click()
            password.send_keys(Keys.CONTROL, 'a')
            password.send_keys(auth['password'])
        log('LOGIN FORM: password entered (value hidden)')

        submit = WebDriverWait(browser, 10).until(
            lambda d: visible_field(d, auth['submit_selector']) or
            visible_field(d, 'button:not([disabled])'))
        if not submit.is_enabled():
            log('LOGIN ERROR: submit button is disabled')
            return False
        submit.click()
        log('LOGIN FORM: submitted; waiting for redirect')
        WebDriverWait(browser, auth['login_timeout_seconds']).until(
            lambda d: not on_login_page(d))
        log('LOGIN FORM: left login page; awaiting camera dashboard')
        return True
    except (TimeoutException, WebDriverException) as exc:
        log('LOGIN ERROR: {}: {}'.format(type(exc).__name__, str(exc)[:180]))
        return False


def restart_browser(browser, watchdog, reason):
    log('Restarting Chrome: {}'.format(reason))
    append_log(CFG['logs']['refresh'], '{} | Browser restart: {}'.format(
        datetime.now().strftime('%d/%m/%Y %H:%M:%S'), reason))
    if browser is not None:
        try:
            browser.quit()
        except Exception:
            pass
    time.sleep(CFG['authentication']['restart_delay_seconds'])
    browser = create_browser()
    wait_for_page(browser)
    watchdog.reset()
    return browser


def wait_for_page(browser):
    WebDriverWait(browser, CFG['window']['ready_timeout']).until(
        lambda d: d.execute_script('return document.readyState') == 'complete')




# Reference image supplied by the user (embedded PNG).
SIDEBAR_ICON = "iVBORw0KGgoAAAANSUhEUgAAACIAAAAbCAIAAACWUMrwAAABW0lEQVRIDbXBUYkAMQxF0Vslj7iolMiolMqIlMqIkywEFhY6A/sz5wxJfG9I4ntDEt8bkvjekMT3hiQuc8611pyTf3P3cw4vhiQumXkaMNvem3dzTsDdeTEkccnM3YCIANydd6uZWVXxZEjikpm7AREBuDvvVjOzquLJkMQlM3cDIgJwd96tZmZVxZMhiUtm7gZEBODuwGpmVlX8sZqZVRVPhiQumbkbEBGAu68GnHP4tfc+56xmZlXFkyGJS2buBkQE4O5zzogA9t78Om01M6sqngxJXDJzNyAiAHcH5pwRYWZVxR+rmVlV8WRI4pKZuwERAbg771Yzs6riyZDEJTN3AyICcHferWZmVcWTIYlLZu4GRATg7rxbzcyqiidDEpeIAM45wFrrNN7NZmZVxZMhicucMyL4t3PO3vucw4shie8NSXxvSOJ7QxLfG5L43pDE94Ykvjck8b0fgMHn6/e+FZEAAAAASUVORK5CYII="


def expanded_sidebar_button(browser):
    """Find the collapse icon only inside a visibly expanded left menu."""
    if not CFG['sidebar']['enabled'] or '/home' not in browser.current_url.lower():
        return None
    png = browser.get_screenshot_as_png()
    frame = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_GRAYSCALE)
    if frame is None:
        return None
    template = cv2.imdecode(np.frombuffer(base64.b64decode(SIDEBAR_ICON), np.uint8), cv2.IMREAD_GRAYSCALE)
    h, w = frame.shape
    viewport = browser.execute_script('return [innerWidth, innerHeight]')
    sx, sy = w / viewport[0], h / viewport[1]
    # Require the wide dark sidebar seen in the reference, not the narrow rail.
    # Search only its upper-right region, using viewport CSS coordinates.
    x0, x1 = int(150*sx), min(w, int(340*sx))
    y1 = min(h, int(100*sy))
    if x1 <= x0 or y1 <= 0:
        return None
    roi = frame[:y1, x0:x1]
    best = None
    for scale in (0.8, 1.0, 1.25, 1.5, 2.0):
        t = cv2.resize(template, None, fx=scale*sx, fy=scale*sy)
        th, tw = t.shape
        if th > roi.shape[0] or tw > roi.shape[1]:
            continue
        _, score, _, loc = cv2.minMaxLoc(cv2.matchTemplate(roi, t, cv2.TM_CCOEFF_NORMED))
        if best is None or score > best[0]:
            best = (score, x0+loc[0]+tw/2, loc[1]+th/2)
    if best is None or best[0] < CFG['sidebar']['match_threshold']:
        return None
    score, x, y = best
    # Verify a broad dark panel below the icon before allowing a click.
    patch = frame[int(220*sy):min(h,int(420*sy)), int(100*sx):int(150*sx)]
    if not patch.size or np.mean(patch < 65) < 0.85:
        return None
    return (round(x/sx), round(y/sy), score)


def collapse_sidebar(browser, watchdog):
    """Return True when a click was attempted; discard old grid baselines."""
    try:
        match = expanded_sidebar_button(browser)
        if match is None:
            return False
        x, y, score = match
        log('SIDEBAR DETECTED: collapse icon match={:.3f}'.format(score))
        # W3C pointer coordinates are relative to the browser viewport.
        actions = ActionChains(browser)
        actions.w3c_actions.pointer_action.move_to_location(x, y)
        actions.click().perform()
        watchdog.reset()
        time.sleep(CFG['sidebar']['settle_seconds'])
        if expanded_sidebar_button(browser) is None:
            log('SIDEBAR: expanded menu no longer detected')
        else:
            log('SIDEBAR: still expanded; will retry on next check')
        return True
    except (WebDriverException, cv2.error, ValueError) as exc:
        log('SIDEBAR CHECK ERROR: {}'.format(exc))
        return False


POSITION_NAMES = ("Top Left", "Top Center", "Top Right",
                  "Middle Left", "Middle Center", "Middle Right",
                  "Bottom Left", "Bottom Center", "Bottom Right")


def get_tiles(browser, screenshot):
    """Use fixed grid slots; prefer actual media bounds when available."""
    h, w = screenshot.shape[:2]
    g = CFG['grid']
    result = browser.execute_script(r"""
      const g=arguments[0], nodes=[];
      function walk(root) {
        for(const e of root.querySelectorAll('*')) {
          nodes.push(e); if(e.shadowRoot) walk(e.shadowRoot);
        }
      }
      walk(document);
      function visible(e) {
        const r=e.getBoundingClientRect(), s=getComputedStyle(e);
        return r.width>=100 && r.height>=70 && s.display!=='none' &&
          s.visibility!=='hidden' && r.right>0 && r.bottom>0 &&
          r.left<innerWidth && r.top<innerHeight;
      }
      const cards=g.camera_card_selector ? nodes.filter(e=>e.matches(g.camera_card_selector)&&visible(e)) : [];
      const players=nodes.filter(e=>e.matches('video,canvas')&&visible(e));
      return {width:innerWidth,height:innerHeight,tiles:(cards.length?cards:players).map(e=>{
        const m=e.querySelector('video,canvas');
        const r=(m&&visible(m)?m:e).getBoundingClientRect();
        return {x:r.left,y:r.top,w:r.width,h:r.height};
      })};
    """, g)
    sx, sy = w/result['width'], h/result['height']
    left,right,top,bottom = g['left']*w,g['right']*w,g['top']*h,g['bottom']*h
    gx,gy=g['gap_x']*w,g['gap_y']*h
    cw,ch=(right-left-2*gx)/3,(bottom-top-2*gy)/3
    if cw<=0 or ch<=0:
        raise ValueError('Invalid 3x3 grid geometry')
    slots={}
    for item in result['tiles']:
        x,y,ww,hh=item['x']*sx,item['y']*sy,item['w']*sx,item['h']*sy
        cx,cy=x+ww/2,y+hh/2
        if not (left<=cx<right and top<=cy<bottom): continue
        col=min(2,int((cx-left)/(cw+gx)))
        row=min(2,int((cy-top)/(ch+gy)))
        idx=row*3+col
        rect=(max(0,int(x)),max(0,int(y)),min(w,int(x+ww)),min(h,int(y+hh)))
        if rect[2]<=rect[0] or rect[3]<=rect[1]: continue
        score=abs(cx-(left+col*(cw+gx)+cw/2))/cw+abs(cy-(top+row*(ch+gy)+ch/2))/ch
        if idx not in slots or score<slots[idx][0]: slots[idx]=(score,rect)
    # Infer missing tile bounds from the visible media in the same grid.
    # These fallback regions are used for OCR only, not freeze detection.
    fallback = []
    for i, name in enumerate(POSITION_NAMES):
        row, col = divmod(i, 3)
        if i in slots:
            rect = slots[i][1]
        else:
            x, y = left + col*(cw+gx), top + row*(ch+gy)
            same_col = [r for j,(_,r) in slots.items() if j%3==col]
            same_row = [r for j,(_,r) in slots.items() if j//3==row]
            if same_col: x = float(np.median([r[0] for r in same_col]))
            if same_row: y = float(np.median([r[1] for r in same_row]))
            rect = (max(0,int(x)), max(0,int(y)), min(w,int(x+cw)), min(h,int(y+ch)))
        fallback.append((name, *rect))
    actual = [(name, *(slots[i][1] if i in slots else (0,0,0,0)))
              for i,name in enumerate(POSITION_NAMES)]
    return actual, fallback


def normalize(text):
    return re.sub(r'\s+', ' ', text or '').lower().strip()


def detect_html_errors(browser):
    """Read visible DOM and open shadow roots; return a list of matched errors.

    Avoid matching hidden text by checking element geometry and computed style.
    """
    return browser.execute_script(r'''
      const phrases = arguments[0];
      const matches = [], seen = new Set();
      function walk(root) {
        for (const el of root.querySelectorAll('*')) {
          if (el.shadowRoot) walk(el.shadowRoot);
          if (!el.textContent) continue;
          const r = el.getBoundingClientRect();
          const s = getComputedStyle(el);
          if (!r.width || !r.height || s.visibility === 'hidden' || s.display === 'none') continue;
          if (r.right <= 0 || r.bottom <= 0 || r.left >= innerWidth || r.top >= innerHeight) continue;
           const txt = (el.innerText || el.textContent).toLowerCase().replace(/\s+/g,' ').trim();
           if (txt.length > 240 || r.width > innerWidth * 0.65 || r.height > innerHeight * 0.55) continue;
          const phrase = phrases.find(p => txt.includes(p.toLowerCase()));
          if (phrase) {
            const key = phrase + ':' + Math.round(r.x/20) + ':' + Math.round(r.y/20);
            if (!seen.has(key)) { seen.add(key); matches.push({phrase, x:r.x+r.width/2, y:r.y+r.height/2, area:r.width*r.height}); }
          }
        }
      }
      walk(document);
      return matches.sort((a,b) => a.area-b.area);
    ''', list(ERROR_PHRASES))


def click_tile_refresh(browser, point, bounds):
    """Click the nearest visible Refresh button inside the error's camera card.

    Never click a global browser/page refresh button by accident.
    """
    return browser.execute_script(r'''
      const pt = arguments[0];
      const settings = arguments[1];
      const candidates = [];
       const bounds = arguments[2];
      function walk(root) {
        for (const el of root.querySelectorAll('*')) {
          if (el.shadowRoot) walk(el.shadowRoot);
          const t = (el.innerText || el.textContent || '').trim();
          if (t.toLowerCase() !== settings.refresh_button_text.toLowerCase()) continue;
          const r = el.getBoundingClientRect();
          if (r.width < settings.min_button_width || r.height < settings.min_button_height) continue;
          const s = getComputedStyle(el);
          if (s.display === 'none' || s.visibility === 'hidden') continue;
          const button = el.closest('button,[role="button"]') || el;
          const b = button.getBoundingClientRect();
          if (b.x+b.width/2 < bounds[0] || b.x+b.width/2 >= bounds[2] || b.y+b.height/2 < bounds[1] || b.y+b.height/2 >= bounds[3]) continue;
           if (button.disabled) continue;
           const distance = Math.hypot((b.x+b.width/2)-pt.x, (b.y+b.height/2)-pt.y);
          candidates.push({button, distance});
        }
      }
      walk(document);
      candidates.sort((a,b) => a.distance-b.distance);
      if (!candidates.length) return false;
      candidates[0].button.click();
      return true;
    ''', point, CFG['html'], bounds)


def scan_ocr(name, tile):
    """One bounded OCR invocation; no Selenium calls in this worker."""
    cfg = CFG['ocr']
    gray = cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    # Include center error text and upper-right offline badge in one image.
    center = gray[int(h*.18):max(int(h*.82),1), int(w*.05):max(int(w*.95),1)]
    badge = gray[:max(1,int(h*.23)), int(w*.60):]
    regions = []
    for region in (center, badge):
        if not region.size:
            continue
        scale = min(float(cfg['tile_scale']), cfg['max_image_width']/region.shape[1])
        region = cv2.resize(region, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
        if np.median(region) < 128:
            region = cv2.bitwise_not(region)
        regions.append(region)
    if not regions:
        return None
    width = max(r.shape[1] for r in regions)
    padded = [cv2.copyMakeBorder(r, 8, 8, 8, width-r.shape[1]+8,
                                cv2.BORDER_CONSTANT, value=255) for r in regions]
    text = normalize(pytesseract.image_to_string(np.vstack(padded),
        lang=cfg['language'], config='--psm {}'.format(cfg['page_segmentation_mode']),
        timeout=cfg['timeout_seconds']))
    return next((phrase for phrase in ERROR_PHRASES
                 if re.search(r'\b' + re.escape(phrase) + r'\b', text)), None)


class OCRWorker:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1)
        self.future = None
        self.pending = None
        self.generation = 0
        self.failures = 0
        self.cooldown = 0
        self.last_scan = {}
        self.cursor = 0

    def reset(self):
        # Discard results from screenshots captured before a recovery.
        self.generation += 1
        self.last_scan.clear()

    def poll(self, screenshot, tiles, known_errors):
        cfg = CFG['ocr']
        now = time.monotonic()
        results = {}
        if self.future is not None and self.future.done():
            name, generation = self.pending
            try:
                phrase = self.future.result()
                self.failures = 0
                if phrase and generation == self.generation and name not in known_errors:
                    log('OCR DETECTED: {}: {}'.format(name, phrase))
                    results[name] = phrase
            except Exception as exc:
                self.failures += 1
                log('OCR ERROR: {}: {} (consecutive={})'.format(name, exc, self.failures))
                if self.failures >= cfg['max_consecutive_failures']:
                    self.cooldown = now + cfg['cooldown_seconds']
                    self.failures = 0
                    log('OCR COOLDOWN: {}s; DOM and pixel monitoring remain active'.format(cfg['cooldown_seconds']))
            self.future = None
            self.pending = None
        if not cfg['enabled'] or self.future is not None or now < self.cooldown:
            return results
        # Round-robin, at most one outstanding job; never queue screenshots.
        for offset in range(len(tiles)):
            i = (self.cursor + offset) % len(tiles)
            name, x1, y1, x2, y2 = tiles[i]
            if name in known_errors or name in results:
                continue
            if now - self.last_scan.get(name, float('-inf')) < cfg['retry_seconds']:
                continue
            tile = screenshot[y1:y2, x1:x2]
            if not tile.size:
                continue
            self.cursor = (i+1) % len(tiles)
            self.last_scan[name] = now
            self.pending = (name, self.generation)
            self.future = self.pool.submit(scan_ocr, name, tile.copy())
            break
        return results

    def close(self):
        self.pool.shutdown(wait=True)


def timestamp_image(tile, name):
    settings = CFG['timestamp_pixels']
    if tile is None or tile.size == 0:
        return None
    h, w = tile.shape[:2]
    crop = tile[int(h * settings['crop_top']):int(h * settings['crop_bottom']),
                int(w * settings['crop_left']):int(w * settings['crop_right'])]
    if crop.size == 0:
        return None
    if settings['save_debug_crops']:
        folder = BASE_DIR / 'timestamp_debug'
        folder.mkdir(exist_ok=True)
        cv2.imwrite(str(folder / (name.replace(' ', '_') + '.png')), crop)
    return cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)


class TimestampWatchdog:
    def __init__(self):
        self.states = {}
        self.last_status = 0
        self.blank_since = {}

    def reset(self):
        self.states.clear()
        self.last_status = 0
        self.blank_since = {}

    def blank_errors(self, screenshot, tiles):
        now = time.monotonic()
        cfg = CFG['blank_screen']
        errors = {}
        for name,x1,y1,x2,y2 in tiles:
            tile = screenshot[y1:y2,x1:x2]
            h,w = tile.shape[:2]
            roi = tile[int(h*.25):int(h*.85),int(w*.08):int(w*.92)]
            kind = None
            if roi.size:
                if np.mean(np.all(roi >= cfg['white_threshold'],axis=2)) >= cfg['fraction']:
                    kind = 'blank white feed'
                elif np.mean(np.all(roi <= cfg['black_threshold'],axis=2)) >= cfg['fraction']:
                    kind = 'blank black feed'
            if kind is None:
                self.blank_since.pop(name,None)
                continue
            previous, start = self.blank_since.get(name,(kind,now))
            if previous != kind: start = now
            self.blank_since[name] = (kind,start)
            if now-start >= cfg['seconds']: errors[name] = kind
        return errors

    def check(self, browser, screenshot, errors, tiles):
        now = time.monotonic()
        report = now - self.last_status >= CFG['status_seconds']
        settings = CFG['timestamp_pixels']
        frozen = []
        if report:
            log("========== CAMERA STATUS: {} cameras ==========".format(len(tiles)))
        for name, x1, y1, x2, y2 in tiles:
            tile = screenshot[y1:y2, x1:x2]
            current = timestamp_image(tile, name) if tile.size else None
            camera_id = name
            if not tile.size:
                self.states.pop(camera_id, None)
            state = self.states.setdefault(camera_id, {'image': None, 'last_change': now})
            old = state['image']
            fraction = 0.0
            if current is not None:
                if old is None or old.shape != current.shape:
                    state['image'] = current.copy()
                    state['last_change'] = now
                else:
                    diff = cv2.absdiff(old, current)
                    fraction = np.count_nonzero(diff > settings['pixel_threshold']) / diff.size
                    if fraction >= settings['min_changed_fraction']:
                        state['last_change'] = now
                        state['image'] = current.copy()
            stalled = int(now - state['last_change'])
            if name in errors:
                status = 'ERROR: ' + errors[name]
            elif not tile.size:
                status = 'NOT VISIBLE'
            elif stalled >= CFG['frozen_seconds']:
                status = 'FROZEN'
            elif current is None:
                status = 'TIMESTAMP MISSING'
            elif old is None or old.shape != current.shape:
                status = 'INITIALIZING'
            elif fraction >= settings['min_changed_fraction']:
                status = 'ACTIVE'
            else:
                status = 'UNCHANGED - WATCHING'
            if report:
                log('{:<30} | {:<25} | unchanged={:>4}s | pixel_change={:.3f}%'.format(
                    name, status, stalled, fraction * 100))
            if current is not None and stalled >= CFG['frozen_seconds'] and name not in errors:
                frozen.append(name)
        if report:
            log('===================================')
            self.last_status = now
        return frozen


def refresh_page(browser, watchdog, reason):
    log('Refreshing entire Wyze page: {}'.format(reason))
    append_log(CFG['logs']['refresh'], '{} | {}'.format(
        datetime.now().strftime('%d/%m/%Y %H:%M:%S'), reason))
    watchdog.reset()
    try:
        browser.refresh()
        wait_for_page(browser)
        log('Page refreshed; waiting for camera streams')
    except Exception as exc:
        log('Refresh error: {}'.format(exc))
    return time.monotonic() + CFG['recovery_seconds']


def main():
    browser = None
    watchdog = TimestampWatchdog()
    ocr_worker = OCRWorker()
    # After a camera-specific refresh, allow 30 seconds before trying again.
    retries = {}
    page_reloads = 0
    healthy_since = None
    auth_failures = 0
    auth_retry_after = 0
    last_auth_status = 0
    auth_pending_since = None
    try:
        browser = create_browser()
        wait_for_page(browser)
        log('Wyze monitor started; check={}s freeze={}s'.format(
            CFG['check_seconds'], CFG['frozen_seconds']))
        recovery_until = time.monotonic() + CFG['recovery_seconds']
        while True:
            try:
                now = time.monotonic()
                state, current_url = auth_page_state(browser)
                if now - last_auth_status >= CFG['status_seconds']:
                    log('AUTH CHECK: state={} url={}'.format(state, current_url.split('?')[0]))
                    last_auth_status = now
                if state == 'auth_pending':
                    if auth_pending_since is None:
                        auth_pending_since = now
                    if now - auth_pending_since < CFG['authentication']['login_timeout_seconds']:
                        time.sleep(CFG['check_seconds'])
                        continue
                    log('AUTH CHECK: authentication redirect timed out')
                    state = 'login'
                else:
                    auth_pending_since = None
                if state in ('login', 'portal'):
                    ocr_worker.reset()
                    log('LOGIN DETECTED: Wyze authentication required ({})'.format(state))
                    if now < auth_retry_after:
                        log('AUTH COOLDOWN: waiting {}s before another attempt'.format(int(auth_retry_after - now)))
                        time.sleep(min(CFG['check_seconds'], auth_retry_after - now))
                        continue
                    # Fill the actual page shown on screen before restarting Chrome.
                    # Restart only when this attempt fails; then try once in the fresh browser.
                    logged_in = login_if_needed(browser)
                    if not logged_in and state != 'portal':
                        browser = restart_browser(browser, watchdog, 'Login attempt did not complete')
                        logged_in = login_if_needed(browser)
                    retries.clear()
                    watchdog.reset()
                    if logged_in:
                        auth_failures = 0
                        auth_retry_after = 0
                        log('LOGIN RECOVERY: continuing monitoring')
                    else:
                        auth_failures += 1
                        auth_retry_after = time.monotonic() + CFG['authentication']['retry_cooldown_seconds']
                        log('LOGIN RECOVERY: waiting for verification or cooldown')
                    recovery_until = time.monotonic() + CFG['recovery_seconds']
                    continue
                if state == 'dashboard_url' and collapse_sidebar(browser, watchdog):
                    ocr_worker.reset()
                    retries.clear()
                    recovery_until = time.monotonic() + CFG['recovery_seconds']
                    time.sleep(CFG['check_seconds'])
                    continue
                for entry in browser.get_log('browser'):
                    if entry.get('level') == 'SEVERE':
                        append_log(CFG['logs']['console'], str(entry))
                if CFG['auth_callback_fragment'] in browser.current_url:
                    recovery_until = time.monotonic() + CFG['recovery_seconds']
                elif state == 'dashboard_url' and time.monotonic() >= recovery_until:
                    png = browser.get_screenshot_as_png()
                    screenshot = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
                    if screenshot is None:
                        raise ValueError('Cannot decode screenshot')
                    html_errors = detect_html_errors(browser)
                    tiles, scan_tiles = get_tiles(browser, screenshot)
                    viewport = browser.execute_script('return [innerWidth, innerHeight]')
                    sx = screenshot.shape[1] / viewport[0]
                    sy = screenshot.shape[0] / viewport[1]
                    camera_errors = {}
                    for err in html_errors:
                        for name,x1,y1,x2,y2 in scan_tiles:
                            if x1 <= err['x']*sx < x2 and y1 <= err['y']*sy < y2:
                                camera_errors[name] = err['phrase']
                                break
                    for name,phrase in watchdog.blank_errors(screenshot,tiles).items():
                        camera_errors.setdefault(name,phrase)
                    camera_errors.update(ocr_worker.poll(screenshot, scan_tiles, camera_errors))
                    frozen = watchdog.check(browser,screenshot,camera_errors,tiles)
                    for name in frozen:
                        camera_errors.setdefault(name,'frozen timestamp')
                    now = time.monotonic()
                    for name in list(retries):
                        if name not in camera_errors and now >= retries[name][1] + max(90, CFG['ocr']['retry_seconds'] * 3):
                            del retries[name]
                    if not camera_errors and not retries and not watchdog.blank_since:
                        # Reset escalation only after a sustained healthy interval.
                        if all(now-v['last_change'] < CFG['frozen_seconds'] for v in watchdog.states.values()):
                            if healthy_since is None: healthy_since = now
                            if now-healthy_since >= CFG['frozen_seconds']: page_reloads = 0
                    else:
                        healthy_since = None
                    reload_reasons = []
                    for name,x1,y1,x2,y2 in scan_tiles:
                        if name not in camera_errors: continue
                        reason = name + ': ' + camera_errors[name]
                        attempts, deadline = retries.get(name,(0,0))
                        if now < deadline: continue
                        if attempts >= CFG['max_tile_retries']:
                            reload_reasons.append(reason + ' (retry limit)')
                            continue
                        bounds = [x1/sx,y1/sy,x2/sx,y2/sy]
                        point = {'x':(x1+x2)/2/sx,'y':(y1+y2)/2/sy}
                        if click_tile_refresh(browser,point,bounds):
                            ocr_worker.reset()
                            watchdog.states.pop(name, None)
                            log('TILE REFRESH: {} attempt {}'.format(reason,attempts+1))
                            append_log(CFG['logs']['refresh'], reason)
                            retries[name] = (attempts+1,time.monotonic()+CFG['tile_retry_seconds'])
                        else:
                            reload_reasons.append(reason + ' (no tile Refresh button)')
                    if reload_reasons:
                        ocr_worker.reset()
                        reason = '; '.join(reload_reasons)
                        if page_reloads >= CFG['max_page_reloads']:
                            browser = restart_browser(browser,watchdog,reason)
                            page_reloads = 0
                            recovery_until = time.monotonic()+CFG['recovery_seconds']
                        else:
                            recovery_until = refresh_page(browser,watchdog,reason)
                            page_reloads += 1
                        retries.clear()
                        healthy_since = None
            except Exception as exc:
                log('Monitoring error: {}'.format(exc))
            time.sleep(CFG['check_seconds'])
    except KeyboardInterrupt:
        log('Stopped by user')
    finally:
        ocr_worker.close()
        if browser is not None:
            try:
                browser.quit()
            except Exception:
                pass
        log('Wyze monitor stopped')

if __name__ == '__main__':
    main()
