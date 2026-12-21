"""Capture the development UI while navigating one real result (read-only)."""

import json
import os
import time
from pathlib import Path
from urllib.parse import quote
from urllib.error import URLError
from urllib.request import urlopen

from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC

base = 'http://127.0.0.1:8000'
out = Path('/captures')
project = os.environ.get('PROJECT', '')
workspace = os.environ.get('WORKSPACE', '')
opening_only = os.environ.get('OPENING_ONLY') == '1'
for attempt in range(60):
    try:
        catalog = json.load(urlopen(base + '/api/control/catalog', timeout=10)); break
    except (ConnectionError, URLError):
        if attempt == 59: raise
        time.sleep(1)
if not project:
    project = next((p['slug'] for p in catalog['projects']), '')
if workspace and workspace not in {w['workspace_id'] for w in catalog['external_workspaces']}:
    raise ValueError('Unknown external WORKSPACE')
options = webdriver.ChromeOptions()
options.add_argument('--headless'); options.add_argument('--no-sandbox')
with webdriver.Chrome(options=options) as browser:
    wait = WebDriverWait(browser, 30)
    browser.execute_cdp_cmd('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':'dark'}]})
    for width, height in [(1366, 768), (1920, 1080)]:
        browser.set_window_size(width, height)
        def capture(name: str) -> None:
            """Publish the rendered viewport, never an HTML placeholder."""
            assert browser.save_screenshot(str(out / f'{width}-{name}.png'))
        browser.get(base + '/projects')
        wait.until(lambda d: d.find_element(By.NAME,'name').get_attribute('value') or 'connecta el disc' in d.find_element(By.ID,'project-message').text)
        capture('projecte-i-dades')
        if opening_only:
            browser.find_element(By.ID, 'open-projects').click()
            picker = wait.until(EC.visibility_of_element_located((By.ID,'project-picker'))); capture('biblioteca')
            picker.find_element(By.CSS_SELECTOR,'form[method=dialog] button').click()
            browser.find_element(By.CLASS_NAME, 'about-trigger').click()
            wait.until(EC.visibility_of_element_located((By.ID,'about-action'))); capture('quant-a')
            browser.switch_to.active_element.send_keys(Keys.ESCAPE)
            assert catalog['projects'] == json.load(urlopen(base + '/api/control/catalog'))['projects']
            assert browser.find_element(By.ID, 'plan-view-link').get_attribute('aria-disabled') == 'true'
            print(width, browser.find_element(By.ID, 'status-project-name').text,
                  browser.find_element(By.ID, 'project-message').text, flush=True)
            continue
        browser.get(base + '/projects?project=' + quote(project))
        wait.until(lambda d: d.find_element(By.ID, 'status-project-name').text or not project)
        capture('fonts-desades')
        browser.find_element(By.ID, 'open-projects').click()
        picker = wait.until(EC.visibility_of_element_located((By.ID,'project-picker')))
        capture('projectes'); picker.find_element(By.CSS_SELECTOR,'form[method=dialog] button').click()
        if not project: continue
        browser.find_element(By.ID,'plan-view-link').click()
        wait.until(EC.visibility_of_element_located((By.ID,'configure-seed-selection'))); capture('pla')
        if not workspace and browser.find_element(By.ID,'segment-open-review').get_attribute('aria-disabled') == 'true':
            print(f'{width}: revisió pendent d’inferència'); continue
        browser.find_element(By.ID,'segment-open-review').click()
        if workspace:
            browser.get(base + '/review?project=external:' + quote(workspace))
        wait.until(EC.visibility_of_element_located((By.CSS_SELECTOR,'.leaflet-control-container')))
        wait.until(lambda d: '(' in d.find_element(By.ID,'review-link').text)
        capture('revisio')
        if browser.find_element(By.ID,'analysis-link').get_attribute('aria-disabled') == 'true':
            print(f'{width}: anàlisi pendent de revisió'); continue
        browser.find_element(By.ID,'analysis-link').click()
        wait.until(lambda d: d.find_element(By.ID,'metrics').text.strip())
        capture('analisi')
        wait.until(lambda d: d.find_element(By.ID,'flow-export').get_attribute('href'))
        browser.find_element(By.ID,'flow-export').click()
        wait.until(lambda d: d.find_element(By.ID,'collection').get_attribute('value'))
        capture('exportacio')
        assert browser.find_element(By.ID,'export-actor').get_attribute('value') == 'Furtiu'
        print(f'{width}: navigation + plan editor + export form verified')
