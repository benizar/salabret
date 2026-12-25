"""Exercise the complete first view with real saves, preflights and a local preparation."""

import json
from math import dist
import tempfile
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import parse_qs, urlsplit

from selenium import webdriver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select, WebDriverWait


def exercise(browser: webdriver.Chrome) -> None:
    """Use a disposable backend; accept no clipped actions or unsolicited dialogs."""
    base = 'http://web:8000'
    browser.get(base + '/segment?project=calada-local')
    wait = WebDriverWait(browser, 30)
    by_id = lambda name: browser.find_element(By.ID, name)
    field = lambda name: browser.find_element(By.NAME, name)
    js = browser.execute_script
    wait.until(lambda _: by_id('status-project-name').text == 'Calada de prova')
    wait.until(lambda _: by_id('configure-seed-selection').is_displayed())
    wait.until(lambda _: '1 llavor elegible' in by_id('seed-selection-summary').text)
    session_id = wait.until(lambda _: js('return window.SalabretSession.current?.id'))
    assert 'tota la capa' in by_id('seed-selection-summary').text
    assert 'CPU' in by_id('device-summary').text and not field('device').is_displayed()
    def dark_chrome() -> bool:
        return js("return getComputedStyle(document.documentElement).colorScheme==='dark' && getComputedStyle(document.querySelector('.suite-header')).backgroundColor===getComputedStyle(document.querySelector('.desk-status')).backgroundColor")
    browser.execute_cdp_cmd('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':'dark'}]})
    wait.until(lambda _: dark_chrome())
    def lightness(el) -> int:
        return js('const s=getComputedStyle(arguments[0]).backgroundColor,c=document.createElement("canvas").getContext("2d");c.fillStyle=s;c.fillRect(0,0,1,1);return Math.max(...c.getImageData(0,0,1,1).data.slice(0,3));',el)
    wait.until(lambda _: lightness(field('vocabulary_negative_labels')) < 128)
    help_button = browser.find_element(By.CLASS_NAME, 'about-trigger'); help_button.click()
    about = by_id('about-action'); assert about.is_displayed() and about.find_element(By.TAG_NAME,'img').size['width'] >= 96
    assert not browser.find_elements(By.CSS_SELECTOR,'.suite-header img')
    assert not about.find_elements(By.TAG_NAME,'select')
    browser.execute_cdp_cmd('Emulation.setEmulatedMedia', {'features':[{'name':'prefers-color-scheme','value':'light'}]})
    assert dark_chrome()
    by_id('about-title').click(); assert about.is_displayed()
    assert not browser.find_elements(By.CSS_SELECTOR, 'dialog[open]')
    about.find_element(By.XPATH, '../button[contains(@class,"actions-close")]').click()
    wait.until(lambda _: not about.is_displayed()); assert browser.switch_to.active_element == help_button
    help_button.click(); browser.switch_to.active_element.send_keys(Keys.ESCAPE)
    wait.until(lambda _: not about.is_displayed()); assert browser.switch_to.active_element == help_button

    def screenshot(name: str) -> None:
        assert browser.save_screenshot(str(Path('/captures') / f'{name}.png'))

    def fits() -> bool:
        return js('''const nodes = [document.querySelector('.segment-grid'), ...document.querySelectorAll('dialog[open]')];
                     return nodes.every(el => el.scrollWidth <= el.clientWidth + 1) &&
                          document.documentElement.scrollWidth <= innerWidth + 1;''')

    def close_dialog(dialog: str) -> None:
        browser.switch_to.active_element.send_keys(Keys.ESCAPE)
        wait.until(lambda _: not by_id(dialog).is_displayed())

    by_id('open-map-resources').click()
    table = by_id('map-resources').find_element(By.TAG_NAME, 'table')
    wait.until(lambda _: 'WMS d’un any anterior' in table.text)
    entries = table.find_elements(By.CSS_SELECTOR, 'tbody tr')
    assert any('WMS d’un any anterior' in row.text and 'Campanya' in row.text for row in entries)
    assert any('WMS de prova' in row.text and 'Servidor' in row.text for row in entries)
    assert not browser.find_elements(By.ID, 'resource-context-map')
    search = by_id('map-resource-search')
    search.send_keys('2023')
    assert 'WMS d’un any anterior' in table.text and 'WMS de prova' not in table.text
    search.clear()
    search.send_keys('cap-capa')
    assert 'Cap capa coincideix' in by_id('map-resource-status').text
    search.send_keys(Keys.CONTROL, 'a', Keys.NULL, Keys.BACKSPACE)
    by_id('new-map-resource').click()
    entry = by_id('map-resource-form')
    for key, value in {'label': 'WMS afegit', 'url': 'http://web:8000/reference-wms',
                       'layer': 'extra', 'attribution': 'Prova'}.items():
        entry.find_element(By.NAME, key).send_keys(value)
    entry.find_element(By.CSS_SELECTOR, 'button[type=submit]').click()
    wait.until(lambda _: 'WMS afegit' in table.text)
    close_dialog('map-resources')

    def guide_panel(view: str) -> None:
        browser.set_window_size(820,768); by_id('open-guide').click()
        assert view in by_id('guide-action').find_element(By.TAG_NAME, 'h2').text
        by_id('open-guide').click()
        wait.until(lambda _: not by_id('guide-action').is_displayed() and by_id('open-guide').get_attribute('aria-expanded') == 'false')
        assert browser.switch_to.active_element == by_id('open-guide')
        browser.set_window_size(1366,768)

    def responsive_actions() -> None:
        for width, height in ((3840, 2160), (2560, 1440), (1920, 1080), (1366, 768),
                              (1024, 600), (820, 768), (390, 844), (320, 740)):
            browser.set_window_size(width, height)
            problems = browser.execute_async_script('''
              const done = arguments[0];
              requestAnimationFrame(() => requestAnimationFrame(() => {
                const controls = [...document.querySelectorAll(
                  '.suite-header :is(nav a, select, button), .tool-ribbon button, .map-actions button'
                )].filter(e => e.getClientRects().length);
                const rects = controls.map(e => e.getBoundingClientRect());
                const problems = [];
                if (document.documentElement.scrollWidth > innerWidth + 1) {
                    problems.push(`page ${document.documentElement.scrollWidth}/${innerWidth}`);
                }
                rects.forEach((a, i) => {
                    const name = controls[i].id || controls[i].textContent.trim();
                    if (a.left < -1 || a.right > innerWidth + 1) problems.push(`${name}: ${a.left}–${a.right}`);
                    rects.slice(i + 1).forEach((b, j) => {
                        if (!(a.right <= b.left + 1 || b.right <= a.left + 1 ||
                              a.bottom <= b.top + 1 || b.bottom <= a.top + 1)) {
                            problems.push(`${name} / ${controls[i + j + 1].id}`);
                        }
                    });
                });
                done(problems);
              }));
            ''')
            assert not problems, f'Controls overlap or overflow at {width}×{height}: {browser.current_url}: {problems}'
        browser.set_window_size(1366, 768)

    # Validate a saved configuration at desktop, laptop, tablet and phone sizes.
    for width, height in ((1920, 1080), (1366, 768), (900, 800), (390, 844), (320, 740)):
        browser.set_window_size(width, height)
        assert js('''const cards=[...document.querySelectorAll('.run-option')].map(e=>e.getBoundingClientRect());
            return cards.every((a,i)=> cards.slice(i+1).every(b=>a.right<=b.left+1 || b.right<=a.left+1 || a.bottom<=b.top+1 || b.bottom<=a.top+1)) &&
            [...document.querySelectorAll('.run-option')].every(e=>e.scrollWidth<=e.clientWidth+1);'''), 'Run controls overlap or overflow'
        assert js('''const r=n=>document.querySelector(`[name=${n}]`).getBoundingClientRect();
            const a=r('gallery_enabled'), b=r('visual_limit'); return a.right<=b.left && a.top<b.bottom && b.top<a.bottom;'''), 'Gallery controls must share one row'
        assert js('''return [...document.querySelectorAll('.suite-header nav a,.project-tools button:not([hidden])')]
                     .every(el=>{const r=el.getBoundingClientRect();return r.left>=0 && r.right<=innerWidth+1;});''')
        by_id('validate-project').click()
        wait.until(lambda _: by_id('execute-project').is_enabled())
        assert not browser.find_elements(By.CSS_SELECTOR, 'dialog[open]') and fits()
        assert js("const r=arguments[0].getBoundingClientRect();return r.top>=0 && r.bottom<=innerHeight+1", by_id('execute-project'))
        assert not by_id('execution-panel').is_displayed(), 'No result before a job'
        screenshot(f'{width}-validada')
        by_id('open-preflight').click()
        wait.until(lambda _: by_id('preflight-dialog').is_displayed())
        assert fits() and 'Capa de punts' in by_id('preflight-grid').text
        assert by_id('execution-estimate').is_displayed()
        screenshot(f'{width}-comprovacions')
        close_dialog('preflight-dialog')
        assert browser.switch_to.active_element == by_id('open-preflight')

    # Saved / draft / blocked are distinct. Change the sample, then correct
    # the real server error by following the link for the failed check.
    browser.set_window_size(1366, 768)
    # Let the real server finish a successful preflight, but delay delivery
    # to the form until the user has edited it. The old verdict is unusable.
    js('''const real = window.fetch;
          window.fetch = async (...args) => {
            const r = await real(...args);
            if (String(args[0]).split('?')[0].endsWith('/preflight')) {
              window.fetch = real;
              const json = r.json.bind(r);
              r.json = async () => { const result = await json();
                await new Promise(resolve => window.deliverPreflight = resolve); return result; };
            }
            return r;
          };''')
    by_id('validate-project').click()
    wait.until(lambda _: js("return typeof window.deliverPreflight === 'function'"))
    field('vocabulary_negative_labels').send_keys('roof')
    browser.execute_async_script('const done=arguments[0]; window.deliverPreflight(); requestAnimationFrame(done);')
    assert not by_id('execute-project').is_enabled() and not by_id('open-preflight').is_displayed()
    by_id('configure-seed-selection').click()
    Select(by_id('selection-mode')).select_by_value('fids')
    field('source_fids').send_keys('9999')
    by_id('accept-seed-selection').click()
    assert '9999' in by_id('seed-selection-summary').text
    assert not by_id('execute-project').is_enabled() and not by_id('open-preflight').is_displayed()
    by_id('validate-project').click()
    wait.until(lambda _: by_id('calada-actions').get_attribute('data-validation') == 'blocked')
    assert not browser.find_elements(By.CSS_SELECTOR,'dialog[open]')
    assert not by_id('execute-project').is_enabled()
    screenshot('bloquejada')
    by_id('open-preflight').click()
    problem = by_id('preflight-grid').find_element(By.CSS_SELECTOR, 'li:first-child')
    assert problem.get_attribute('data-status') == 'error' and '9999' in problem.text
    problem.find_element(By.TAG_NAME, 'button').click()
    assert by_id('seed-selection-dialog').is_displayed() and browser.switch_to.active_element == by_id('selection-mode')
    Select(by_id('selection-mode')).select_by_value('all')
    field('region_enabled').click()
    assert Select(by_id('region-basemap')).first_selected_option.get_attribute('value') == 'local'
    assert by_id('region-native-crs').text == 'EPSG:25831'
    by_id('accept-seed-selection').click()
    assert 'quatre límits' in by_id('seed-selection-message').text
    wait.until(lambda _: by_id('region-fit-layer').is_enabled())
    by_id('region-fit-layer').click()
    wait.until(lambda _: js("return document.querySelector('#region-background img')?.naturalWidth === 768"))
    Select(by_id('region-basemap')).select_by_visible_text('WMS de prova')
    wait.until(lambda _: 'Cartografia de prova' in by_id('region-map-status').text)
    area = by_id('region-map')
    js('arguments[0].scrollIntoView({block:"center"})',area)
    # Read in one browser operation: GetMap can replace the img between two
    # separate WebDriver commands during a pan or wheel zoom.
    image = lambda: js("return document.querySelector('#region-background img')?.src || ''")
    def span(url):
        b = list(map(float,parse_qs(urlsplit(url).query)['BBOX'][0].split(',')))
        return b[2]-b[0]
    buttons = browser.find_elements(By.CSS_SELECTOR, '.region-buttons button')
    assert len(buttons) == 5 and all(button.accessible_name and button.find_elements(By.TAG_NAME, 'svg') for button in buttons)
    first_url = image()
    by_id('region-zoom-in').send_keys(Keys.ENTER); wait.until(lambda _: span(image()) < span(first_url))
    by_id('region-zoom-out').click(); wait.until(lambda _: span(image()) == span(first_url))
    ActionChains(browser).move_to_element(area).click_and_hold().move_by_offset(16,12).release().perform()
    wait.until(lambda _: image() != first_url); assert not field('region_extent').get_attribute('value')
    js('const r=arguments[0].getBoundingClientRect();arguments[0].dispatchEvent(new WheelEvent("wheel",{bubbles:true,cancelable:true,clientX:r.x+r.width/2,clientY:r.y+r.height/2,deltaY:-90}))',area)
    wait.until(lambda _: span(image()) < span(first_url))
    by_id('region-fit-layer').click(); by_id('region-draw').click()
    assert by_id('region-draw').get_attribute('aria-pressed') == 'true'
    js('arguments[0].scrollIntoView({block:"center"})',area)
    ActionChains(browser).move_to_element_with_offset(area,-30,-24).click_and_hold().move_by_offset(60,48).release().perform()
    pasted = field('region_extent').get_attribute('value')
    coords = list(map(float,parse_qs(pasted)['BBOX'][0].split(',')))
    assert coords[0] < 350000 < coords[2] and coords[1] < 4550000 < coords[3]
    assert by_id('region-outline').is_displayed() and by_id('region-draw').get_attribute('aria-pressed') == 'false'
    js('document.querySelector(".region-map-tools").scrollIntoView({block:"start"})')
    screenshot('regio-wms')
    first_url = image()
    area.send_keys(Keys.ARROW_RIGHT)
    wait.until(lambda _: image() != first_url); assert field('region_extent').get_attribute('value') == pasted
    Select(by_id('region-basemap')).select_by_visible_text('WMS no disponible')
    wait.until(lambda _: 'WMS no disponible' in by_id('region-map-status').text)
    box = field('region_extent'); box.clear(); box.send_keys('1,1,2,2')
    wait.until(lambda _: by_id('eligible-seed-count').text == '0 llavors elegibles')
    coords = [349990,4549990,350021,4550010]
    box.clear(); box.send_keys('BBOX=349990,4549990,350021,4550010&SRS=EPSG:25831')
    wait.until(lambda _: by_id('eligible-seed-count').text == '1 llavor elegible')
    by_id('accept-seed-selection').click()
    assert 'regió EPSG:25831' in by_id('seed-selection-summary').text

    assert not by_id('browse-imagery').is_displayed() and not field('name').is_displayed()
    by_id('specialized-models').find_element(By.CSS_SELECTOR, 'button[aria-label]').click()
    assert browser.find_element(By.CSS_SELECTOR,'dialog[open] .parameter-grid').is_displayed() and fits()
    browser.switch_to.active_element.send_keys(Keys.ESCAPE)

    options_height = lambda: browser.find_element(By.CLASS_NAME, 'run-options-grid').size['height']
    gallery_height = options_height()
    js('arguments[0].scrollIntoView({block:"start"})',by_id('run-heading')); screenshot('galeria-en-linia')
    field('gallery_enabled').click()
    assert field('visual_limit').is_displayed() and not field('visual_limit').is_enabled()
    assert options_height() == gallery_height
    Select(field('prepare_only')).select_by_value('false')
    assert 'Màscares candidates' in by_id('execution-plan-summary').text
    Select(field('prepare_only')).select_by_value('true')
    by_id('validate-project').click()
    wait.until(lambda _: by_id('project-state').text == 'Esborrany comprovat')
    assert by_id('status-calada-name').text.endswith('*')
    assert not by_id('execute-project').is_enabled()
    by_id('save-plan').click()
    wait.until(lambda _: by_id('status-project-name').text == 'Calada de prova' and by_id('execute-project').is_enabled())
    wait.until(lambda _: browser.switch_to.active_element == by_id('run-heading'))
    screenshot('execucio-cpu')
    saved = json.load(urlopen(base+'/api/control/projects/calada-local'))
    assert saved['run']['operators'] == []
    assert saved['run']['visual_limit'] == 0
    assert saved['selection']['region'] == {'crs':'EPSG:25831','bbox':coords}
    by_id('configure-seed-selection').click()
    assert not by_id('region-background').find_elements(By.TAG_NAME,'img') and field('region_enabled').is_selected()
    close_dialog('seed-selection-dialog')

    # Only the fixture project runs, in CPU prepare-only mode. Exercise the
    # immutable view and clone with no model downloads or original user data.
    assert field('prepare_only').get_attribute('value') == 'true'
    by_id('execute-project').click()
    wait.until(lambda _: by_id('launch-dialog').is_displayed())
    by_id('cancel-launch').click()
    assert not json.load(urlopen(base+'/api/control/jobs'))
    by_id('execute-project').click()
    assert by_id('launch-actor').get_attribute('value') == 'Furtiu'
    by_id('launch-actor').send_keys(Keys.ENTER)
    def finished(_: webdriver.Chrome) -> bool:
        jobs = json.load(urlopen(base+'/api/control/jobs?project_slug=calada-local'))
        if jobs and jobs[0]['state'] == 'failed':
            details = json.load(urlopen(base+f"/api/control/jobs/{jobs[0]['job_id']}/log"))
            raise AssertionError(details['log'])
        return by_id('inspect-frozen').is_displayed()

    WebDriverWait(browser, 100).until(finished)
    assert by_id('project-form').is_displayed() and not field('name').is_enabled()
    assert by_id('calada-actions').is_displayed() and not by_id('execute-project').is_enabled()
    assert not by_id('request-delete').is_enabled()
    job = json.load(urlopen(base+'/api/control/jobs?project_slug=calada-local'))[0]
    events = json.load(urlopen(base+f"/api/control/jobs/{job['job_id']}/events"))
    assert not any(e['stage'] == 'gallery' for e in events)
    assert [e['completed'] for e in events if e['stage'] in {'prepare','outputs','finished'} and e['state']=='running'] == [0,1,2]
    assert job['operators'] == ['Furtiu']
    screenshot('calada-immutable')
    by_id('inspect-frozen').click()
    assert fits() and 'Furtiu' in by_id('frozen-dialog').text and 'Desactivada' in by_id('frozen-dialog').text
    assert 'Regió del pla' in by_id('frozen-dialog').text
    screenshot('fitxa-immutable'); close_dialog('frozen-dialog')
    # Preparation never unlocks the result stages, even with review.gpkg on disk.
    assert by_id('segment-open-review').get_attribute('aria-disabled') == 'true'
    original = json.load(urlopen(base+'/api/control/projects/calada-local/execution'))
    by_id('new-calada').click()
    by_id('new-calada-form').find_element(By.CSS_SELECTOR,'button[type=submit]').click()
    wait.until(lambda _: 'draft=1' in browser.current_url and by_id('validate-project').is_enabled())
    assert not by_id('inspect-frozen').is_displayed() and not by_id('execute-project').is_enabled()
    by_id('save-plan').click(); wait.until(lambda _: 'calada=calada-2' in browser.current_url and 'draft=1' not in browser.current_url)
    by_id('validate-project').click(); wait.until(lambda _: by_id('execute-project').is_enabled())
    by_id('execute-project').click(); by_id('launch-actor').clear(); by_id('launch-actor').send_keys('Segona execució', Keys.ENTER)
    WebDriverWait(browser,100).until(finished)
    second = json.load(urlopen(base+'/api/control/projects/calada-local/execution?calada=calada-2'))
    assert second['operators'] == ['Segona execució'] and second['workspace_id'] != original['workspace_id']
    assert json.load(urlopen(base+'/api/control/projects/calada-local/execution')) == original
    Select(by_id('calada-select')).select_by_value('resultat-fixture')
    wait.until(lambda _: by_id('segment-open-analysis').get_attribute('href'))
    assert by_id('flow-export').get_attribute('href')
    by_id('segment-open-review').click()
    wait.until(lambda _: by_id('execution-link').get_attribute('href') and 'calada=resultat-fixture' in by_id('execution-link').get_attribute('href'))
    wait.until(lambda _: '1 ROI' in by_id('coverage-counts').text and '0 pendents' in by_id('counter').text)
    assert '2 xips' in by_id('coverage-counts').text
    assert not browser.find_elements(By.CSS_SELECTOR, '.grade-legend')
    assert by_id('grade-filter').is_displayed()
    wait.until(lambda _: js("return document.querySelector('#map canvas.leaflet-zoom-animated') !== null"))
    wait.until(lambda _: js("return !!document.querySelector('#map .leaflet-surveyRois-pane canvas')"))
    wait.until(lambda _: js("return document.querySelector('#map img.leaflet-image-layer')?.complete"))
    ActionChains(browser).move_to_element(by_id('split-view')).move_to_element(by_id('fit-coverage')).perform()
    wait.until(lambda _: 'tota la cobertura' in by_id('action-tooltip').text)
    by_id('fit-coverage').click()
    assert js("""
        const bg = id => getComputedStyle(document.getElementById(id)).backgroundColor;
        return bg('accept') === 'rgb(23, 78, 80)' && bg('edit') === bg('draw')
            && bg('edit') !== bg('accept') && bg('edit') !== bg('review-link');
    """)
    by_id('split-view').click()
    wait.until(lambda _: js("""
        return ['#map', '#overview-map'].every(
            id => document.querySelector(`${id} img.leaflet-image-layer`)?.naturalWidth > 0);
    """))
    assert by_id('map').rect['x'] >= by_id('overview-map').rect['x'] + by_id('overview-map').rect['width']
    assert Select(by_id('overview-scale')).first_selected_option.text == '4×'
    Select(by_id('overview-scale')).select_by_value('6')
    assert js("return !document.querySelector('#overview-map .leaflet-control-zoom')")

    def comparison_marks_fit() -> bool:
        return js("""
            const map = document.getElementById('map'), overview = document.getElementById('overview-map');
            const left = document.getElementById('overview-comparison-frame');
            if (left.getBoundingClientRect().width === 0) return false;
            const frame = left.querySelector('.comparison-extent').getBBox();
            const leftCross = left.querySelector('.comparison-crosshair').getBBox();
            const expected = [
                map.clientWidth / 6, map.clientHeight / 6,
                overview.clientWidth / 2, overview.clientHeight / 2,
            ];
            return [frame.width, frame.height,
                    leftCross.x + leftCross.width / 2, leftCross.y + leftCross.height / 2,
            ].every((value, i) => Math.abs(value - expected[i]) <= 2);
        """)

    wait.until(lambda _: comparison_marks_fit())
    assert not browser.find_elements(By.CSS_SELECTOR, '.review-detail .comparison-frame')
    assert not browser.find_elements(By.ID, 'toggle-comparison-frame')
    legend = browser.find_element(By.CLASS_NAME, 'leaflet-control-layers-toggle')
    assert not browser.find_elements(By.ID, 'overview-basemap')
    divider = by_id('review-map-splitter')
    overview = by_id('overview-map')
    start_width = overview.rect['width']
    ActionChains(browser).drag_and_drop_by_offset(divider, 64, 0).perform()
    assert overview.rect['width'] == start_width + 64
    wait.until(lambda _: comparison_marks_fit())
    wait.until(lambda _: js("""
        const detail = document.getElementById('map');
        const image = detail.querySelector('.leaflet-image-layer');
        return image?.naturalWidth > 0 && Math.abs(image.getBoundingClientRect().width - detail.clientWidth) <= 2;
    """))
    divider.send_keys(Keys.ARROW_LEFT)
    assert overview.rect['width'] == start_width + 48
    by_id('split-view').click()
    assert not divider.is_displayed()
    assert not by_id('overview-comparison-frame').is_displayed()
    by_id('split-view').click()
    assert overview.rect['width'] == start_width + 48
    wait.until(lambda _: comparison_marks_fit())
    ActionChains(browser).double_click(divider).perform()
    assert overview.rect['width'] == start_width
    divider.send_keys(Keys.HOME)
    wait.until(lambda _: js("""
        const bounds = document.getElementById('overview-map').getBoundingClientRect();
        return ['.comparison-controls', '#overview-scale', '#comparison-basemap'].every(selector => {
            const rect = document.querySelector(selector).getBoundingClientRect();
            return rect.width > 0 && rect.left >= bounds.left && rect.right <= bounds.right;
        });
    """))
    ActionChains(browser).double_click(divider).perform()
    responsive_actions()
    if not by_id('review-basemap').is_displayed():
        legend.send_keys(Keys.ENTER)
    wait.until(lambda _: by_id('review-basemap').is_displayed())
    Select(by_id('review-basemap')).select_by_visible_text('WMS de prova')
    wait.until(lambda _: js("""
        return ['#map', '#overview-map'].every(id =>
            [...document.querySelectorAll(`${id} .leaflet-tile-loaded`)].some(tile =>
                new URL(tile.src).searchParams.get('layers') === 'ok'));
    """))
    assert by_id('split-view').get_attribute('aria-pressed') == 'true'
    controls = browser.find_element(By.CSS_SELECTOR, '.comparison-controls').rect
    assert controls['y'] - overview.rect['y'] < 20
    scale = Select(by_id('overview-scale'))
    dates = Select(by_id('comparison-basemap'))
    assert dates.first_selected_option.text == 'Mateixa ortofoto'
    dates.select_by_visible_text('WMS d’un any anterior')
    wait.until(lambda _: js("""
        const layers = id => [...document.querySelectorAll(`${id} .leaflet-tile-loaded`)]
            .map(tile => new URL(tile.src).searchParams.get('layers'));
        return layers('#map').includes('ok') && layers('#overview-map').includes('earlier');
    """))
    assert scale.first_selected_option.text == '6×'
    wait.until(lambda _: comparison_marks_fit())
    scale.select_by_value('1')
    assert len(browser.find_elements(By.CSS_SELECTOR, '.map-shell .leaflet-container')) == 2

    def matching_tiles(layer: str) -> bool:
        return js("""
            const tiles = (id, layer) => {
                const container = document.getElementById(id);
                const view = container.getBoundingClientRect();
                return new Map([...container.querySelectorAll('.leaflet-tile-loaded')].flatMap(tile => {
                    const params = new URL(tile.src).searchParams, image = tile.getBoundingClientRect();
                    return params.get('layers') === layer ? [[params.get('bbox'), [
                        image.left - view.left - view.width / 2, image.top - view.top - view.height / 2,
                        image.width,
                    ]]] : [];
                }));
            };
            const base = tiles('map', 'ok'), dates = tiles('overview-map', arguments[0]);
            return [...base].some(([bbox, rect]) =>
                dates.has(bbox) && rect.every((value, i) => Math.abs(value - dates.get(bbox)[i]) <= 2));
        """, layer)

    wait.until(lambda _: matching_tiles('earlier'))
    dates.select_by_visible_text('WMS d’un any posterior')
    wait.until(lambda _: matching_tiles('later'))
    assert overview.value_of_css_property('cursor') == 'grab'
    detail_pane = by_id('map').find_element(By.CSS_SELECTOR, '.leaflet-map-pane')
    before_pan = detail_pane.value_of_css_property('transform')
    drag = ActionChains(browser).move_to_element(overview).click_and_hold().move_by_offset(-48, 24)
    drag.perform()
    assert overview.value_of_css_property('cursor') == 'grabbing'
    drag.release().perform()
    wait.until(lambda _: detail_pane.value_of_css_property('transform') != before_pan
               and matching_tiles('later'))
    responsive_actions()
    by_id('split-view').click()
    wait.until(lambda _: not by_id('detail-date-tag').is_displayed())
    assert not overview.is_displayed()
    by_id('split-view').click()
    wait.until(lambda _: matching_tiles('later'))
    assert scale.first_selected_option.text == '1×'
    scale.select_by_value('6')
    assert dates.first_selected_option.text == 'WMS d’un any posterior'
    wait.until(lambda _: comparison_marks_fit())
    by_id('split-view').click()
    ActionChains(browser).move_to_element(legend).perform()
    wait.until(lambda _: by_id('review-basemap').is_displayed())
    Select(by_id('review-basemap')).select_by_value('local')
    assert not browser.find_elements(By.CSS_SELECTOR,'.actions-dock,.tool-ribbon')
    by_id('open-guide').click(); assert 'Revisió' in by_id('guide-action').find_element(By.TAG_NAME, 'h2').text; close_dialog('guide-action')
    assert dark_chrome() and by_id('status-calada-name').text == 'Resultat sintètic'
    by_id('execution-link').click()
    wait.until(lambda _: by_id('calada-select').get_attribute('value') == 'resultat-fixture' and by_id('segment-open-analysis').get_attribute('href'))
    by_id('segment-open-analysis').click(); wait.until(lambda _: by_id('metrics').text.strip())
    assert 'DeepPVMapper' in by_id('model-review-bars').text
    assert 'no registra l’abast de la deduplicació' in by_id('model-review-scope').text
    assert 'Encara no hi ha màscares editades i acceptades' in by_id('confidence-plots').text
    Select(by_id('review-plot-metric')).select_by_value('scores')
    assert 'no conserva puntuacions' in by_id('confidence-plots').text
    assert browser.execute_async_script("""
        const done = arguments[0];
        import('/web-static/statistics/comparison.js').then(({comparisonCompatibility}) => {
            const experiment = {
                source_sha256: 'source', source_selection_sha256: 'seeds',
                imagery_configuration_sha256: 'imagery',
            };
            const result = {experiment, duplicate_policy: {scope: 'global', iou_threshold: 0.5}};
            const compare = duplicate_policy => comparisonCompatibility(result, {experiment, duplicate_policy});
            done([compare(result.duplicate_policy).compatible, compare(null).issues[0],
                compare({scope: 'proposal_model', iou_threshold: 0.5}).issues[0],
                compare({scope: 'global', iou_threshold: 0.6}).issues[0]]);
        }).catch(error => done(error.message));
    """) == [True, 'falta la política de deduplicació',
             'l’abast de la deduplicació és diferent', 'els llindars de deduplicació són diferents']
    wait.until(lambda _: by_id('flow-export').get_attribute('href'))
    assert dark_chrome() and by_id('status-calada-name').text == 'Resultat sintètic'
    assert browser.find_element(By.CLASS_NAME,'actions-dock').is_displayed()
    responsive_actions()
    guide_panel('Anàlisi')
    screenshot('analisi-calades'); by_id('flow-export').click()
    wait.until(lambda _: by_id('collection').get_attribute('value') == 'masks')
    assert by_id('export-actor').get_attribute('value') == 'Furtiu' and by_id('product').is_enabled()
    assert dark_chrome() and by_id('status-calada-name').text == 'Resultat sintètic'
    responsive_actions()
    by_id('export-actor').clear(); by_id('export-actor').send_keys('Persona que exporta')
    guide_panel('Exportació'); assert by_id('export-actor').get_attribute('value') == 'Persona que exporta'
    mode = Select(by_id('export-package-options').find_element(By.TAG_NAME,'select'))
    assert mode.first_selected_option.get_attribute('value') == 'reference'
    wait.until(lambda _: 'que no es copia' in by_id('export-package-options').text)
    mode.select_by_value('area'); wait.until(lambda _: 'Peces de zona:' in by_id('export-package-options').text)
    assert by_id('pack').is_enabled()
    mode.select_by_value('reference'); wait.until(lambda _: 'Vectors externs referenciats' in by_id('export-package-options').text)
    with tempfile.TemporaryDirectory() as work:
        browser.execute_cdp_cmd('Page.setDownloadBehavior', {'behavior':'allow', 'downloadPath':work})
        by_id('product').click()
        download = Path(work) / 'calada-local-resultat-fixture-masks-reviewed.geojson'
        wait.until(lambda _: download.is_file())
        result = json.loads(download.read_bytes())
        assert [feature['id'] for feature in result['features']] == ['accepted']
        assert result['salabret_export']['exported_by'] == 'Persona que exporta'
    by_id('pack').click()
    wait.until(lambda _: '.salabret' in by_id('location').text and 'Persona que exporta' in by_id('location').text)
    activity = json.load(urlopen(base+'/api/control/projects/calada-local/activity?limit=100'))['events']
    phase_events = [e for e in activity if e['action'] in ('launch', 'analyse', 'geojson', 'package')]
    assert {e['action'] for e in phase_events} == {'launch', 'analyse', 'geojson', 'package'}
    assert {e['session_id'] for e in phase_events} == {session_id}
    screenshot('exportacio-atribuida')
    browser.get(base + '/projects?project=calada-local')
    wait.until(lambda _: by_id('duplicate-project').is_displayed())
    responsive_actions()
    by_id('open-people').click()
    wait.until(lambda _: 'Persona que exporta' in by_id('project-other-people').text and 'Segona execució' in by_id('project-other-people').text)
    close_dialog('people-action')
    by_id('open-journal').click()
    wait.until(lambda _: 'Paquet publicat' in by_id('activity-events').text and 'Anàlisi calculada' in by_id('activity-events').text)
    assert by_id('project-trace').find_element(By.XPATH, 'ancestor::aside').get_attribute('id') == 'actions-panel'
    screenshot('sessions-per-fase')
    by_id('journal-receipts').click()
    Select(by_id('receipt-plan')).select_by_value('calada-2'); by_id('verify-inputs').click()
    wait.until(lambda _: 'Finestres RGB: 1.' in by_id('receipt-status').text)
    by_id('journal-history').click()
    wait.until(lambda _: 'Empremtes comprovades' in by_id('activity-events').text)
    close_dialog('project-trace')
    by_id('open-review-plan').click()
    wait.until(lambda _: by_id('campaign-review-map').is_displayed())
    assert 'resultat-fixture' in by_id('campaign-review-map').get_attribute('href')
    review_people = by_id('campaign-review-people')
    review_people.find_element(By.NAME, 'name').send_keys('Revisora de Campanyes')
    review_people.find_element(By.CSS_SELECTOR, '[type=submit]').click()
    wait.until(lambda _: 'Revisora de Campanyes' in by_id('review-strategy-roster').text)
    close_dialog('campaign-review-action')
    by_id('duplicate-project').click()
    by_id('duplicate-form').find_element(By.CSS_SELECTOR,'button[type=submit]').click()
    wait.until(lambda _: 'project=calada-local-variant' in browser.current_url and field('name').is_enabled())
    assert by_id('browse-imagery').is_enabled()
    browser.refresh()
    wait.until(lambda _: 'variant' in by_id('status-project-name').text)
    by_id('request-delete').click(); close_dialog('delete-dialog')
    # Export and remove ONLY the disposable clone, then import into its freed
    # slot. Both the project picker and a reload must point to the restored one.
    slug = field('slug').get_attribute('value')
    assert slug == 'calada-local-variant'
    with tempfile.TemporaryDirectory() as work:
        archive = Path(work) / f'{slug}.salabret'
        with urlopen(f'{base}/api/control/projects/{slug}/export') as response:
            archive.write_bytes(response.read())
        by_id('request-delete').click()
        by_id('delete-confirmation').send_keys(slug, Keys.ENTER)
        wait.until(lambda _: not by_id('delete-dialog').is_displayed() and field('slug').get_attribute('value') != slug)
        by_id('import-project').click()
        by_id('project-archive').send_keys(str(archive))
        by_id('submit-import-project').click()
        wait.until(lambda _: not by_id('import-project-dialog').is_displayed() and field('slug').get_attribute('value') == slug)
        assert not by_id('execute-project').is_enabled()
    print('OK: validació i correcció, desament, preparació local, calada immutable, clon i restauració')


def exercise_mask_metadata(browser: webdriver.Chrome) -> None:
    """Select overlapping masks and parcels without covering the map with popups."""
    project_url = 'http://web:8000'
    plan = 'project=calada-local&calada=resultat-fixture'
    with urlopen(f'{project_url}/api/control/projects/calada-local/execution?calada=resultat-fixture') as response:
        workspace = json.load(response)['workspace_id']
    feature = {
        'type': 'Feature',
        'id': 'mask-with-evidence',
        'geometry': {
            'type': 'Polygon',
            'coordinates': [[[350025, 4550030], [350029, 4550029], [350037, 4550029],
                             [350040, 4550030], [350041, 4550035], [350040, 4550040],
                             [350025, 4550040], [350025, 4550030]]],
        },
        'properties': {
            'sample_id': 'prepared',
            'source_fids': [1],
            'source_seed_ids': ['seed-original'],
            'source_chip_refs': ['prepared:chip-350050'],
            'representative_prompt_model': 'solarseg',
            'representative_prompt_score': 0.858,
            'automatic_review_grade': 'orange',
            'model_contributions': [
                {'model': 'solarseg', 'roles': ['representative_geometry'], 'mask_ids': ['native-mask-id']},
            ],
        },
    }
    request = Request(
        f'{project_url}/api/workspaces/{workspace}/collections/masks/items/import',
        json.dumps({
            'source_crs': 'EPSG:25831',
            'geojson': {'type': 'FeatureCollection', 'features': [feature, {
                **feature, 'id': 'pilot-target',
                'geometry': {
                    'type': 'Polygon',
                    'coordinates': [[[350095, 4550030], [350107, 4550030], [350107, 4550040],
                                     [350095, 4550040], [350095, 4550030]]],
                },
                'properties': {'sample_id': 'prepared', 'representative_prompt_model': 'deeppvmapper'},
            }]},
        }).encode(),
        {'Content-Type': 'application/json'},
    )
    with urlopen(request) as response:
        assert response.status == 201

    browser.set_window_size(1024, 600)
    browser.get(f'{project_url}/review?{plan}')
    wait = WebDriverWait(browser, 30)
    by_id = lambda name: browser.find_element(By.ID, name)
    current_capture = lambda: by_id('current-id').get_property('textContent')
    wait.until(lambda _: by_id('fit-roi').is_enabled())
    by_id('fit-coverage').click()
    zoom_out = browser.find_element(By.CSS_SELECTOR, '#map .leaflet-control-zoom-out')
    for _ in range(4):
        zoom_out.click()
        wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '#map .leaflet-zoom-anim'))
    # The viewport refresh can replace the seed group, so inspect both buttons together.
    clusters = wait.until(lambda _: browser.execute_script("""
        const captures = document.querySelector('#map .map-cluster-captures button');
        const seeds = document.querySelector('#map .map-cluster-seeds button');
        if (!captures || !seeds) return null;
        const fish = captures.querySelector('.map-cluster-fish');
        return {
            counts: [captures.textContent.trim(), seeds.textContent.trim()],
            captureLabel: captures.getAttribute('aria-label'),
            fishVisible: Boolean(fish?.getBoundingClientRect().width),
            fishDecorative: fish?.getAttribute('aria-hidden') === 'true',
            seedFish: Boolean(seeds.querySelector('.map-cluster-fish')),
        };
    """))
    assert clusters == {
        'counts': ['2', '2'], 'captureLabel': '2 captures · Acosta el mapa',
        'fishVisible': True, 'fishDecorative': True, 'seedFish': False,
    }, clusters
    # The fish points southwest at its recorded seed, even with both pellets clustered.
    wait.until(lambda _: browser.execute_script("""
        const active = document.querySelector('#map .review-marker-active');
        const fish = active?.querySelector('.capture-orientation')?.getCTM();
        const badge = active?.querySelector('.capture-decision')?.getCTM();
        if (!fish || !badge) return false;
        const heading = Math.atan2(fish.b, fish.a) * 180 / Math.PI;
        return heading > 128 && heading < 145 && badge.a > 0
            && Math.abs(badge.b) < 0.001 && Math.abs(badge.c) < 0.001;
    """))
    assert browser.find_element(By.CSS_SELECTOR, '#map .review-marker-active').is_displayed()
    selected_before_zoom = current_capture()
    selected_url = f'{project_url}/api/workspaces/{workspace}/collections/masks/items/{selected_before_zoom}'
    with urlopen(selected_url) as response:
        version_before_zoom = json.load(response)['properties']['_review_version']
    capture_cluster = browser.find_element(By.CSS_SELECTOR, '#map .map-cluster-captures button')
    browser.execute_script("arguments[0].focus({preventScroll: true})", capture_cluster)
    assert browser.switch_to.active_element == capture_cluster
    ActionChains(browser).send_keys(Keys.ENTER).perform()
    wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '#map .map-cluster-captures'))
    assert current_capture() == selected_before_zoom
    with urlopen(selected_url) as response:
        assert json.load(response)['properties']['_review_version'] == version_before_zoom
    assert len(browser.find_elements(By.CSS_SELECTOR, '#map .review-status-marker')) == 3
    Select(by_id('model-filter')).select_by_value('solarseg')
    by_id('fit-coverage').click()
    legend = browser.find_element(By.CSS_SELECTOR, '#map .leaflet-control-layers-toggle')
    ActionChains(browser).move_to_element(legend).perform()
    detections = browser.find_element(By.CSS_SELECTOR, 'label:has(.key-detection) input')
    detections.click()
    wait.until(lambda _: browser.find_elements(By.CSS_SELECTOR, '#map .leaflet-surveyDetections-pane canvas'))
    assert set(browser.execute_async_script("""
        const done = arguments[arguments.length - 1];
        const lastRequest = performance.getEntriesByType('resource').map(e => new URL(e.name))
            .findLast(url => url.pathname.endsWith('/evidence/detections')
                && url.searchParams.get('limit') === '25000');
        fetch(lastRequest).then(response => response.json())
            .then(data => done(data.features.map(feature => feature.properties.detection_id)));
    """)) == {'detection-near', 'detection-far'}
    detections.click()
    for mode in ('capture', 'others', 'all'):
        scope = by_id('review-layer-scope').find_element(By.CSS_SELECTOR, f'input[value="{mode}"]')
        scope.click()
        assert scope.is_selected()
    group = browser.find_element(By.CSS_SELECTOR, '[data-layer-group="review"]')
    visibility = group.find_element(By.CSS_SELECTOR, 'legend input')
    masks = group.find_element(By.CSS_SELECTOR, 'label:has(.key-review) input')
    proposals = group.find_element(By.CSS_SELECTOR, 'label:has(.key-geometry-proposal) input')
    proposals.click()
    assert masks.is_selected() and not proposals.is_selected()
    selected_id = by_id('current-id').text
    visibility.click()
    assert masks.is_selected() and not proposals.is_selected()
    assert not browser.find_elements(By.CSS_SELECTOR, '#map .review-status-marker')
    assert by_id('current-id').text == selected_id
    visibility.click()
    assert masks.is_selected() and not proposals.is_selected()
    assert browser.find_elements(By.CSS_SELECTOR, '#map .review-status-marker')
    proposals.click()
    assert not by_id('reviewer').is_displayed()
    assert browser.execute_script("""
        const reviewer = document.getElementById('reviewer-menu');
        const nav = document.getElementById('workbench-navigation');
        return reviewer.parentElement.classList.contains('window-tools')
            && reviewer.getBoundingClientRect().left >= nav.getBoundingClientRect().right;
    """)
    by_id('reviewer-menu').click()
    assert by_id('reviewer').is_displayed()
    by_id('reviewer-open').click()
    by_id('reviewer-name').clear()
    by_id('reviewer-name').send_keys('Revisora de prova')
    by_id('reviewer-add').click()
    wait.until(lambda _: not by_id('reviewer-form').is_displayed() and by_id('reviewer').is_enabled())
    reviewer = Select(by_id('reviewer'))
    assert reviewer.first_selected_option.text == 'Revisora de prova'
    reviewer.select_by_value('')
    wait.until(lambda _: by_id('reviewer').is_enabled()
               and by_id('reviewer-menu').get_attribute('aria-label') == 'Revisor')
    reviewer.select_by_visible_text('Revisora de prova')
    wait.until(lambda _: by_id('reviewer').is_enabled()
               and 'Revisora de prova' in by_id('reviewer-menu').get_attribute('aria-label'))
    by_id('reviewer-dialog').find_element(By.CSS_SELECTOR, 'header button').click()
    assert not by_id('reviewer-dialog').is_displayed()
    by_id('remove').click()
    assert by_id('actions-tab').get_attribute('aria-selected') == 'true'
    discard_text = by_id('remove-action').text
    assert all(label in discard_text for label in ('Captura contaminada', 'Captura incompleta',
                                                   'Digitalització inviable', 'Dubte'))
    assert 'panells' not in discard_text and 'Captura poc clara' not in discard_text
    assert by_id('remove-confirm').text == 'Confirma el descart'
    assert by_id('remove-confirm').value_of_css_property('background-color') != (
        by_id('remove-cancel').value_of_css_property('background-color')
    )
    reason = lambda key: by_id('remove-action').find_element(By.CSS_SELECTOR, f'input[value="{key}"]')
    assert reason('contaminated_capture').is_selected()
    reason('false_positive').click()
    assert reason('false_positive').is_selected() and not reason('contaminated_capture').is_selected()
    reason('other').click()
    by_id('remove-other-text').send_keys(Keys.ENTER)
    assert by_id('remove-error').text == 'Descriu l’altre motiu.'
    for width in (1024, 390):
        browser.set_window_size(width, 820)
        assert browser.execute_script("""
            const map = document.getElementById('map').getBoundingClientRect();
            const inspector = document.querySelector('.inspector').getBoundingClientRect();
            return map.width > 0 && map.height > 0 &&
                (map.right <= inspector.left || map.bottom <= inspector.top);
        """)
    browser.set_window_size(1024, 600)
    by_id('remove-other-text').send_keys(Keys.ESCAPE)
    assert not by_id('remove-action').is_displayed()
    by_id('remove').click()
    by_id('work-tab').click()
    Select(by_id('model-filter')).select_by_value('all')
    by_id('goto-input').send_keys('accepted', Keys.ENTER)
    by_id('actions-tab').click()
    assert not by_id('remove-action').is_displayed()
    by_id('work-tab').click()
    by_id('goto-input').clear()
    by_id('goto-input').send_keys('mask-with-evidence', Keys.ENTER)
    Select(by_id('model-filter')).select_by_value('solarseg')
    by_id('edit').click()
    assert by_id('actions-tab').get_attribute('aria-selected') == 'true'
    assert by_id('geometry-title').text == 'Ajusta la captura'
    assert by_id('undo-geometry').text == 'Desfer'
    assert by_id('restore-geometry').text == 'Forma original'
    assert by_id('mirror-geometry').get_dom_attribute('aria-pressed') is None
    assert browser.execute_script("""
        const symmetries = document.querySelector('.geometry-symmetries');
        return Math.abs(symmetries.getBoundingClientRect().right
            - symmetries.parentElement.getBoundingClientRect().right) <= 1;
    """)
    by_id('reviewer-menu').click()
    assert by_id('reviewer-dialog').is_displayed()
    by_id('reviewer-dialog').find_element(By.CSS_SELECTOR, 'header button').click()
    limit = by_id('vertex-limit')
    slider = by_id('vertex-slider')
    assert limit.get_property('value') == by_id('vertex-slider').get_attribute('max') == '7'
    assert by_id('vertex-minimum').text == slider.get_attribute('min') == '3'
    assert browser.execute_script("return arguments[0].getBoundingClientRect().right <= "
                                  "arguments[1].getBoundingClientRect().left",
                                  by_id('vertex-minimum'), slider)
    limit.send_keys(Keys.CONTROL, 'a')
    limit.send_keys('5', Keys.TAB)
    wait.until(lambda _: by_id('undo-geometry').is_enabled())
    assert int(limit.get_property('value')) <= 5
    assert not by_id('geometry-feedback').text
    magic = by_id('magic-shape')
    assert magic.text == 'Forma màgica'
    expected_shapes = {
        'rectangle', 'l_shape', 'l_angle', 'hexagon', 'clipped_triangle', 'trapezoid_on_rectangle',
        'clipped_right_trapezoid',
    }
    shape_buttons = lambda: {
        button.get_attribute('data-shape'): button
        for button in by_id('shape-choices').find_elements(By.TAG_NAME, 'button')
    }
    wait.until(lambda _: shape_buttons().keys() == expected_shapes)
    assert all(not button.text and button.get_attribute('title') for button in shape_buttons().values())
    active_colour = by_id('actions-tab').value_of_css_property('background-color')
    assert by_id('review-link').value_of_css_property('background-color') == active_colour
    assert by_id('edit').value_of_css_property('background-color') == active_colour
    vertex_markers = lambda: browser.find_elements(By.CSS_SELECTOR, '#map .marker-icon')
    assert by_id('geometry-vertices').get_attribute('aria-pressed') == 'false' and not vertex_markers()
    by_id('geometry-vertices').click()
    wait.until(lambda _: vertex_markers())
    assert browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center').is_displayed()
    assert not browser.find_element(By.CSS_SELECTOR, '.geometry-handle-e').is_displayed()
    assert by_id('geometry-vertices').value_of_css_property('background-color') == active_colour
    by_id('geometry-vertices').click()
    assert not vertex_markers()
    assert not browser.find_elements(By.CSS_SELECTOR, '.geometry-handle-center')
    decision = lambda: browser.find_element(By.CSS_SELECTOR, '#map .review-marker-active .capture-decision')
    assert decision().is_displayed()
    by_id('geometry-handles').click()
    assert browser.find_element(By.CSS_SELECTOR, '#map .geometry-handle-rotate').size['width'] == 24
    assert not decision().is_displayed()
    assert browser.find_element(By.CSS_SELECTOR, '#map .review-marker-active .capture-fish-disc').is_displayed()
    by_id('geometry-handles').click()
    assert decision().is_displayed()
    assert by_id('geometry-handles').value_of_css_property('background-color') != active_colour
    assert magic.value_of_css_property('background-color') != by_id('accept').value_of_css_property('background-color')
    assert magic.value_of_css_property('background-color') != active_colour
    assert magic.get_dom_attribute('aria-pressed') is None
    assert not by_id('geometry-save-actions').is_displayed()
    assert browser.execute_script("return !!(arguments[0].compareDocumentPosition(arguments[1]) & 4)",
                                  by_id('transform-tools'), by_id('manual-tools'))
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", magic)
    ActionChains(browser).move_to_element(magic).perform()
    wait.until(lambda _: 'girs i simetries' in by_id('action-tooltip').text)
    magic.send_keys(Keys.TAB)
    wait.until(lambda _: by_id('action-tooltip').text.startswith('Envolupant convexa'))
    def set_margin(pixels: int) -> None:
        margin = by_id('geometry-pilot-pixels')
        margin.send_keys(Keys.CONTROL, 'a')
        margin.send_keys(str(pixels), Keys.TAB)

    def click_geometry_action(name: str) -> None:
        button = by_id(name)
        browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", button)
        button.click()

    active_mask = lambda: browser.find_element(By.CSS_SELECTOR, '#map path.review-mask-active')
    set_margin(0)
    magic.click()
    wait.until(lambda _: by_id('shape-preview').text)
    magic_width = active_mask().size['width']
    click_geometry_action('restore-geometry')
    set_margin(8)
    magic.click()
    wait.until(lambda _: by_id('shape-preview').text.endswith('+ 8 px') and slider.is_enabled())
    assert active_mask().size['width'] > magic_width
    click_geometry_action('restore-geometry')
    set_margin(0)
    magic.click()
    wait.until(lambda _: by_id('shape-preview').text and slider.is_enabled())
    vertices = limit.get_property('value')
    assert slider.get_property('value') == vertices
    assert int(slider.get_attribute('max')) == max(7, int(vertices))
    assert not by_id('geometry-feedback').text
    angle = shape_buttons()['l_angle']
    assert angle.get_attribute('title') == 'Angle (braços iguals)'
    angle.click()
    wait.until(lambda _: limit.get_property('value') == '6' and slider.is_enabled())
    angle_width = active_mask().size['width']
    click_geometry_action('undo-geometry')
    set_margin(-1)
    angle.click()
    wait.until(lambda _: by_id('shape-preview').text.endswith('− 1 px') and slider.is_enabled())
    assert active_mask().size['width'] < angle_width
    click_geometry_action('undo-geometry')
    set_margin(0)
    angle.click()
    wait.until(lambda _: limit.get_property('value') == '6' and slider.is_enabled())
    active_path = lambda: active_mask().get_dom_attribute('d')
    angle_path = active_path()
    trapezoid = shape_buttons()['trapezoid_on_rectangle']
    assert trapezoid.get_attribute('title') == 'Trapezi sobre rectangle'
    trapezoid.click()
    wait.until(lambda _: active_path() != angle_path and slider.is_enabled())
    assert limit.get_property('value') == '6'
    right_trapezoid = shape_buttons()['clipped_right_trapezoid']
    assert right_trapezoid.get_attribute('title') == 'Trapezi rectangle amb les cantonades retallades'
    right_trapezoid.click()
    wait.until(lambda _: limit.get_property('value') == '8' and slider.is_enabled())
    by_id('reshape-tools').find_element(By.CSS_SELECTOR, '[data-hull="concave_hull"]').click()
    wait.until(lambda _: by_id('shape-preview').text == 'Envolupant còncava')
    by_id('reshape-tools').find_element(By.CSS_SELECTOR, '[data-hull="convex_hull"]').click()
    wait.until(lambda _: by_id('shape-preview').text == 'Envolupant convexa')
    before_mirror = active_path()
    by_id('mirror-geometry').click()
    wait.until(lambda _: active_path() != before_mirror and slider.is_enabled())
    by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
    assert active_path() == before_mirror
    assert 'Últim canvi desfet' in by_id('geometry-feedback').text
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", by_id('restore-geometry'))
    restore = by_id('restore-geometry')
    assert restore.text == 'Forma original'
    assert restore.get_attribute('title') == 'Torna a la forma original (Ctrl+Maj+Z)'
    assert restore.find_element(By.CSS_SELECTOR, 'use').get_dom_attribute('href').endswith('#restore-shape')
    slider.send_keys(Keys.CONTROL, Keys.SHIFT, 'z')
    assert 'Contorn inicial restaurat' in by_id('geometry-feedback').text
    assert by_id('vertex-slider').get_property('value') == '7'
    by_id('edit').click()
    assert not by_id('geometry-tools').is_displayed()
    by_id('work-tab').click()
    Select(by_id('model-filter')).select_by_value('all')
    Select(by_id('status-filter')).select_by_value('pending')
    by_id('edit').click()
    wait.until(lambda _: by_id('vertex-slider').get_property('value') == '7')
    assert by_id('vertex-slider').get_property('value') == '7'
    robot = by_id('geometry-pilot')
    assert by_id('reshape-tools').find_element(By.TAG_NAME, 'legend').text == 'Autoformes'
    assert not robot.text and robot.get_attribute('aria-label') == 'Pilot automàtic d’edició'
    assert robot.find_element(By.CSS_SELECTOR, 'use').get_dom_attribute('href').endswith('#robot')
    set_margin(1)
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", robot)
    ActionChains(browser).move_to_element(robot).perform()
    wait.until(lambda _: 'Forma màgica. Aplica la forma i el marge' in by_id('action-tooltip').text)
    robot.click()
    wait.until(lambda _: by_id('shape-preview').text.endswith('+ 1 px'))
    assert magic.get_attribute('aria-pressed') == 'true'
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items/mask-with-evidence') as response:
        assert json.load(response)['properties']['_review_state'] == 'pending'
    angle = shape_buttons()['l_angle']
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", angle)
    angle.click()
    wait.until(lambda _: by_id('vertex-limit').get_property('value') == '6' and slider.is_enabled())
    by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
    set_margin(-1)
    assert angle.get_attribute('aria-pressed') == 'true'
    by_id('accept').click()
    wait.until(lambda _: current_capture() == 'pilot-target')
    assert by_id('edit').get_attribute('aria-pressed') == robot.get_attribute('aria-pressed') == 'true'
    assert by_id('actions-tab').get_attribute('aria-selected') == 'true'
    wait.until(lambda _: by_id('shape-preview').text or by_id('geometry-feedback').text)
    assert by_id('shape-preview').text == 'Angle (braços iguals) − 1 px', by_id('geometry-feedback').text
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/geometry-usage') as response:
        steps = json.load(response)['sequences']
    assert any(step['tools'][0].startswith('auto_edit:') and step['tools'][1:] == ['buffer'] for step in steps)
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items/pilot-target') as response:
        assert json.load(response)['properties']['_review_state'] == 'pending'
    by_id('accept').click()
    wait.until(lambda _: by_id('counter').get_property('textContent') == 'Sense elements'
               and by_id('work-tab').is_enabled())
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'pilot-target' and by_id('work-tab').is_enabled())
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", robot)
    robot.click()
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'mask-with-evidence' and by_id('edit').is_enabled())
    by_id('edit').click()
    by_id('work-tab').click()
    Select(by_id('status-filter')).select_by_value('all')
    by_id('edit').click()
    by_id('vertex-slider').send_keys(Keys.HOME)
    wait.until(lambda _: by_id('undo-geometry').is_enabled())
    def editing_layout() -> list[int]:
        return browser.execute_script("""
            const inspector = document.querySelector('.inspector');
            const tools = document.getElementById('geometry-tools');
            const map = document.getElementById('map');
            return [tools.offsetTop, inspector.scrollHeight, map.clientWidth, map.clientHeight];
        """)
    before_warning = editing_layout()
    by_id('next').click()
    assert by_id('draft-navigation').is_displayed()
    assert editing_layout() == before_warning
    assert current_capture() == 'mask-with-evidence'
    by_id('stay-with-draft').click()
    assert not by_id('draft-navigation').is_displayed()
    assert by_id('undo-geometry').is_enabled()
    by_id('geometry-title').send_keys('d')
    assert not by_id('doubt-dialog').is_displayed()
    by_id('geometry-title').send_keys('?')
    wait.until(lambda _: by_id('doubt-dialog').is_displayed())
    browser.switch_to.active_element.send_keys(Keys.ESCAPE)
    assert not by_id('doubt-dialog').is_displayed() and by_id('undo-geometry').is_enabled()
    by_id('geometry-title').send_keys('?')
    by_id('doubt-dialog').find_element(By.CSS_SELECTOR, '[value=documentation]').click()
    wait.until(lambda _: current_capture() == 'accepted' and by_id('undo').is_enabled())
    item_url = f'{project_url}/api/workspaces/{workspace}/collections/masks/items/mask-with-evidence'

    def review_count(status: str) -> int:
        option = by_id('status-filter').find_element(By.CSS_SELECTOR, f'option[value="{status}"]')
        return int(option.get_property('textContent').rsplit('(', 1)[1].rstrip(')'))

    with urlopen(item_url) as response:
        properties = json.load(response)['properties']
    assert not properties['_review_geometry_edited'] and properties['review_follow_up'] == 'documentation'
    assert review_count('doubt') == 1
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'mask-with-evidence' and by_id('edit').is_enabled())
    by_id('vertex-slider').send_keys(Keys.HOME)
    wait.until(lambda _: by_id('undo-geometry').is_enabled())
    edited_path = active_path()
    by_id('geometry-title').send_keys(Keys.DELETE)
    wait.until(lambda _: by_id('remove-action').is_displayed())
    browser.switch_to.active_element.send_keys(Keys.ESCAPE)
    assert by_id('geometry-tools').is_displayed() and active_path() == edited_path
    by_id('remove').click()
    wait.until(lambda _: by_id('remove-action').is_displayed())
    assert by_id('remove-geometry-note').is_displayed()
    reason('contaminated_capture').send_keys(Keys.ENTER)
    wait.until(lambda _: current_capture() == 'accepted' and by_id('undo').is_enabled())
    with urlopen(item_url) as response:
        properties = json.load(response)['properties']
    assert not properties['_review_geometry_edited'] and properties['_review_decision'] == 'remove'
    assert properties['_review_removal_reason'] == 'contaminated_capture'
    assert by_id('geometry-tools').is_displayed()
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'mask-with-evidence' and by_id('edit').is_enabled())
    by_id('vertex-slider').send_keys(Keys.HOME)
    wait.until(lambda _: by_id('undo-geometry').is_enabled())
    by_id('geometry-title').send_keys(Keys.ENTER)
    wait.until(lambda _: current_capture() == 'accepted' and by_id('geometry-tools').is_displayed())
    assert by_id('edit').get_attribute('aria-pressed') == 'true'
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items/mask-with-evidence') as response:
        properties = json.load(response)['properties']
    assert properties['_review_state'] == 'reviewed' and properties['_review_geometry_edited']
    assert review_count('edited') == 1 and review_count('accepted') == 1
    edited_marker = browser.find_element(By.CSS_SELECTOR, '#map [data-status="edited"] .capture-fish-disc')
    assert edited_marker.value_of_css_property('fill') == 'rgb(0, 114, 178)'
    markers = browser.find_elements(By.CSS_SELECTOR, '#map .review-status-marker')
    active_marker, = (marker for marker in markers if 'review-marker-active' in marker.get_attribute('class'))
    assert int(active_marker.value_of_css_property('z-index')) == max(
        int(marker.value_of_css_property('z-index')) for marker in markers
    )
    assert active_marker.find_element(By.CSS_SELECTOR, '.capture-status-disc').value_of_css_property('stroke') == 'rgb(0, 197, 255)'
    by_id('geometry-vertices').click()
    browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center').send_keys(Keys.ARROW_RIGHT)
    by_id('accept').click()
    wait.until(lambda _: current_capture() == 'pilot-target' and by_id('work-tab').is_enabled())
    assert by_id('edit').get_attribute('aria-pressed') == 'true'
    assert by_id('geometry-vertices').get_attribute('aria-pressed') == 'true' and vertex_markers()
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'accepted' and by_id('undo').is_enabled())
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'mask-with-evidence' and by_id('edit').is_enabled())
    by_id('actions-tab').click()
    by_id('fit-current').click()
    browser.find_element(By.CSS_SELECTOR, '#map .leaflet-control-zoom-out').click()
    wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '#map .leaflet-zoom-anim'))
    wait.until(lambda _: by_id('split-geometry').is_displayed())
    by_id('split-geometry').click()
    for parts, selector, fraction in (
        (2, 'path.review-mask-active', 0.32), (3, 'path.geometry-cut-selected', 0.55),
        (3, 'path.geometry-cut-selected', 0.55),
    ):
        if parts == 3 and len(browser.find_elements(By.CSS_SELECTOR, '#map path.geometry-cut-part')) == 3:
            by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
            wait.until(lambda _: len(browser.find_elements(By.CSS_SELECTOR, '#map path.geometry-cut-part')) == 2)
        vertices = browser.execute_script("""
            const map = document.getElementById('map').getBoundingClientRect();
            const part = document.querySelector('#map ' + arguments[0]).getBoundingClientRect();
            const x = Math.floor(part.left + part.width * arguments[1]) - Math.floor((map.left + map.right) / 2);
            const y = Math.floor((map.top + map.bottom) / 2);
            return [[x, Math.floor(part.top) - y - 24],
                    [x + 4, Math.floor((part.top + part.bottom) / 2) - y],
                    [x, Math.ceil(part.bottom) - y + 20]];
        """, selector, fraction)
        for x, y in vertices:
            ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).click().perform()
        assert len(browser.find_elements(By.CSS_SELECTOR, '#map path.geometry-cut-vertex')) == 3
        x, y = vertices[-1]
        ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).context_click().perform()
        wait.until(lambda _: by_id('geometry-feedback').text == f'{parts} captures')
        assert len(browser.find_elements(By.CSS_SELECTOR, '#map path.geometry-cut-part')) == parts
        assert len(browser.find_elements(By.CSS_SELECTOR, '#map path.geometry-cut-selected')) == 1
        assert by_id('split-geometry').get_attribute('aria-pressed') == 'true'
    by_id('accept').click()
    wait.until(lambda _: current_capture() == 'accepted' and by_id('work-tab').is_enabled())
    assert by_id('geometry-tools').is_displayed()
    by_id('undo').click()
    wait.until(lambda _: current_capture() == 'mask-with-evidence' and by_id('edit').is_enabled())
    by_id('edit').click()
    by_id('work-tab').click()
    Select(by_id('model-filter')).select_by_value('solarseg')
    assert len(browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask')) == 1
    by_id('work-tab').click()
    for action, gesture in (('multi-select', 'fes clic'), ('box-select', 'Maj premuda i arrossega')):
        ActionChains(browser).move_to_element(by_id(action)).perform()
        wait.until(lambda _: gesture in by_id('action-tooltip').text)
    by_id('split-view').click()
    assert browser.execute_script("return getComputedStyle(arguments[0], '::after').width",
                                  by_id('review-map-splitter')) == '4px'
    by_id('fit-current').click()
    by_id('metadata-tab').click()
    wait.until(lambda _: browser.find_elements(By.CSS_SELECTOR, '#map path.evidence-parcel'))
    browser.find_element(By.CSS_SELECTOR, '#map path.review-mask-active').click()
    assert by_id('metadata-tab').get_attribute('aria-selected') == 'true'
    assert not browser.find_elements(By.CSS_SELECTOR, '#map .leaflet-popup, #mask-info')
    assert 'Confiança mitjana' in by_id('active-mask-data').text
    by_id('toggle-mask-summary').click()
    assert not by_id('active-mask-summary').is_displayed()
    assert 'Confiança mitjana' in by_id('mask-facts').text
    assert 'Xip d’origen' in by_id('mask-facts').text
    assert 'prepared:chip-350050' in by_id('mask-facts').text
    assert 'native-mask-id' not in by_id('mask-evidence').text
    by_id('mask-model-details').find_element(By.XPATH, 'preceding-sibling::summary').click()
    assert 'native-mask-id' in by_id('mask-model-details').text
    assert not by_id('details').is_displayed()
    by_id('toggle-mask-summary').click()

    # Click just outside the active mask, inside the underlying parcel.
    offset = browser.execute_script("""
        const map = document.getElementById('map').getBoundingClientRect();
        const mask = document.querySelector('#map path.review-mask-active').getBoundingClientRect();
        const x = Math.ceil(mask.right) + 10;
        const y = Math.floor((mask.top + mask.bottom) / 2);
        if (!document.elementFromPoint(x, y)?.matches('path.evidence-parcel')) return null;
        return [x - Math.floor((map.left + map.right) / 2),
                y - Math.floor((map.top + map.bottom) / 2)];
    """)
    assert offset is not None
    ActionChains(browser).move_to_element_with_offset(by_id('map'), *offset).click().perform()
    wait.until(lambda _: 'parcel·la-fixture' in by_id('parcel-facts').text)
    assert 'parcel·la-fixture' in by_id('active-mask-data').text
    assert not by_id('mask-evidence').is_displayed()
    assert not by_id('accept').is_enabled() and by_id('edit').is_enabled()
    assert not browser.find_elements(By.CSS_SELECTOR, '.leaflet-popup, .leaflet-tooltip')
    assert not browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask-active')
    assert not browser.find_elements(By.CSS_SELECTOR, '#map .review-marker-selected')
    by_id('edit').click()
    assert by_id('new-capture').is_displayed() and not by_id('transform-tools').is_displayed()
    by_id('new-capture').click()
    assert by_id('accept-geometry').is_enabled()
    click_geometry_action('cancel-geometry')
    assert not by_id('accept').is_enabled()
    assert not browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask-active')
    by_id('edit').click()
    by_id('metadata-tab').click()
    browser.find_element(By.CSS_SELECTOR, '#map path.review-mask').click()
    wait.until(lambda _: by_id('mask-facts').is_displayed())
    assert 'mask-with-evidence' in by_id('mask-facts').text
    assert 'mask-with-evidence' in by_id('active-mask-data').text
    assert not by_id('parcel-metadata').is_displayed()
    assert not browser.find_elements(By.CSS_SELECTOR, '.leaflet-popup')

    by_id('work-tab').click()
    Select(by_id('model-filter')).select_by_value('all')
    by_id('goto-input').clear()
    by_id('goto-input').send_keys('pilot-target', Keys.ENTER)
    wait.until(lambda _: current_capture() == 'pilot-target' and by_id('accept').is_enabled())
    by_id('accept').click()
    wait.until(lambda _: current_capture() == 'mask-with-evidence' and by_id('model-filter').is_enabled())
    Select(by_id('model-filter')).select_by_value('solarseg')
    Select(by_id('status-filter')).select_by_value('accepted')
    wait.until(lambda _: 'Sense elements' in by_id('counter').text)
    by_id('omit-model').click()
    dialog = by_id('omit-model-dialog')
    assert 'SolarSeg' in dialog.text
    dialog.find_element(By.CSS_SELECTOR, '[value=omit]').click()
    wait.until(lambda _: by_id('review-complete').is_displayed())
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items') as response:
        masks = {item['id']:item['properties'] for item in json.load(response)['features']}
    assert masks['accepted']['_review_decision'] == 'include'
    assert masks['pilot-target']['_review_state'] == 'reviewed'
    assert masks['mask-with-evidence']['_review_removal_reason'] == 'model_omitted'
    by_id('split-view').click()
    by_id('draw').click()
    draft = lambda: browser.find_element(By.CSS_SELECTOR, '#map path.review-draft')
    assert by_id('geometry-title').text == 'Crea una captura'
    assert not by_id('magic-shape').is_displayed()
    assert not by_id('geometry-pilot').is_displayed()
    assert by_id('geometry-pilot-pixels').is_displayed()
    map_size = by_id('map').size
    assert abs(draft().size['width'] - map_size['width'] / 4) <= 3
    assert abs(draft().size['height'] - min(map_size['height'], map_size['width']) / 10) <= 3
    initial_path = draft().get_dom_attribute('d')
    by_id('geometry-vertices').click()
    initial_left = draft().rect['x']
    left_vertex = min(marker.rect['x'] for marker in vertex_markers())
    center_handle = lambda: browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center')
    ActionChains(browser).drag_and_drop_by_offset(center_handle(), 18, 5).perform()
    assert abs(draft().rect['x'] - initial_left - 18) <= 2
    assert abs(min(marker.rect['x'] for marker in vertex_markers()) - left_vertex - 18) <= 2
    center_handle().send_keys(Keys.ARROW_RIGHT)
    assert abs(min(marker.rect['x'] for marker in vertex_markers()) - left_vertex - 19) <= 2
    by_id('restore-geometry').send_keys(Keys.CONTROL, Keys.SHIFT, 'z')
    assert draft().get_dom_attribute('d') == initial_path
    by_id('geometry-handles').click()
    corner = lambda: browser.find_element(By.CSS_SELECTOR, '.geometry-handle-ne')
    original_height = draft().size['height']
    ActionChains(browser).drag_and_drop_by_offset(corner(), 25, -25).perform()
    assert draft().size['height'] > original_height
    before_edge = draft().rect
    east = browser.find_element(By.CSS_SELECTOR, '.geometry-handle-e')
    ActionChains(browser).drag_and_drop_by_offset(east, -20, 10).perform()
    narrower = draft().rect
    assert abs(narrower['width'] - before_edge['width'] + 20) <= 2
    assert narrower['height'] == before_edge['height']
    assert narrower['x'] == before_edge['x']
    before_north = draft().get_dom_attribute('d')
    north = browser.find_element(By.CSS_SELECTOR, '.geometry-handle-n')
    ActionChains(browser).drag_and_drop_by_offset(north, 10, 12).perform()
    shorter = draft().rect
    assert abs(shorter['height'] - narrower['height'] + 12) <= 2
    assert shorter['width'] == narrower['width']
    assert shorter['y'] + shorter['height'] == narrower['y'] + narrower['height']
    by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
    assert draft().get_dom_attribute('d') == before_north
    center = browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center')
    original_left = draft().rect['x']
    ActionChains(browser).drag_and_drop_by_offset(center, 20, 0).perform()
    assert abs(draft().rect['x'] - original_left - 20) <= 2
    before_key = center.rect
    map_pane = by_id('map').find_element(By.CSS_SELECTOR, '.leaflet-map-pane')
    map_position = map_pane.value_of_css_property('transform')
    center.send_keys(Keys.ARROW_RIGHT, Keys.ARROW_RIGHT, Keys.ARROW_UP)
    assert center.rect['x'] == before_key['x'] + 2
    assert center.rect['y'] == before_key['y'] - 1
    assert map_pane.value_of_css_property('transform') == map_position
    def handle_position(name: str) -> tuple[float, float]:
        marker = browser.find_element(By.CSS_SELECTOR, f'.geometry-handle-{name}')
        box = marker.rect
        return box['x'] + box['width'] / 2, box['y'] + box['height'] / 2

    def arrows_follow_handle_axes() -> bool:
        return browser.execute_script("""
            const center = document.querySelector('.geometry-handle-center').getBoundingClientRect();
            return ['nw', 'ne', 'se', 'sw', 'n', 'e', 's', 'w'].every(name => {
                const handle = document.querySelector(`.geometry-handle-${name}`);
                const box = handle.getBoundingClientRect();
                const x = box.x + box.width / 2 - center.x - center.width / 2;
                const y = box.y + box.height / 2 - center.y - center.height / 2;
                const rotation = getComputedStyle(handle.querySelector('svg')).rotate;
                const angle = CSSNumericValue.parse(rotation).to('rad').value
                    - (name.length === 2 ? Math.PI / 4 : 0);
                const alignment = Math.abs((x * Math.cos(angle) + y * Math.sin(angle)) / Math.hypot(x, y));
                return alignment > 0.995;
            });
        """)

    assert arrows_follow_handle_axes()
    rotation_handle = browser.find_element(By.CSS_SELECTOR, '.geometry-handle-rotate')
    assert rotation_handle.is_displayed()
    assert dist(handle_position('rotate'), handle_position('center')) < 80
    before_rotate = draft().get_dom_attribute('d')
    ActionChains(browser).drag_and_drop_by_offset(rotation_handle, 35, 18).perform()
    assert draft().get_dom_attribute('d') != before_rotate
    assert arrows_follow_handle_axes()
    assert by_id('geometry-handles').get_attribute('aria-pressed') == 'true'
    west, east_point = handle_position('w'), handle_position('e')
    north_point, south = handle_position('n'), handle_position('s')
    width = dist(west, east_point)
    height = dist(north_point, south)
    assert abs(east_point[1] - west[1]) > 12
    along = [round((target - origin) / width * 25) for origin, target in zip(west, east_point)]
    east = browser.find_element(By.CSS_SELECTOR, '.geometry-handle-e')
    ActionChains(browser).drag_and_drop_by_offset(east, *along).perform()
    assert arrows_follow_handle_axes()
    assert abs(dist(west, handle_position('w'))) <= 2
    assert abs(dist(handle_position('w'), handle_position('e')) - width - 25) <= 3
    assert abs(dist(handle_position('n'), handle_position('s')) - height) <= 2
    by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
    assert dist(handle_position('e'), east_point) <= 2
    by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
    assert draft().get_dom_attribute('d') == before_rotate
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", by_id('geometry-freehand'))
    by_id('geometry-freehand').click()
    assert 'Marca els vèrtexs' in by_id('geometry-hint').text
    assert not browser.find_elements(By.CSS_SELECTOR, '#map path.review-draft')
    by_id('geometry-freehand').send_keys(Keys.ESCAPE)
    assert draft().is_displayed() and by_id('geometry-freehand').text == 'Dibuixa a mà'
    by_id('geometry-freehand').click()
    for x, y in ((-40, -30), (40, -30), (40, 30), (-40, -30)):
        ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).click().perform()
    wait.until(lambda _: by_id('geometry-freehand').text == 'Dibuixa a mà')
    assert draft().is_displayed() and by_id('vertex-slider').get_attribute('max') == '3'
    by_id('undo-geometry').send_keys(Keys.CONTROL, 'z')
    wait.until(lambda _: draft().get_dom_attribute('d') == before_rotate)
    browser.execute_script("arguments[0].scrollIntoView({block: 'center'})", by_id('restore-geometry'))
    by_id('restore-geometry').send_keys(Keys.CONTROL, Keys.SHIFT, 'z')
    assert draft().get_dom_attribute('d') == initial_path
    by_id('cancel-geometry').click()
    assert not browser.find_elements(By.CSS_SELECTOR, '#map path.review-draft')
    items_url = f'{project_url}/api/workspaces/{workspace}/collections/masks/items'
    with urlopen(items_url) as response:
        assert len(json.load(response)['features']) == len(masks)
    by_id('work-tab').click()
    Select(by_id('model-filter')).select_by_value('all')
    Select(by_id('status-filter')).select_by_value('all')
    by_id('goto-input').clear()
    by_id('goto-input').send_keys('mask-with-evidence', Keys.ENTER)
    wait.until(lambda _: by_id('current-id').text == 'mask-with-evidence')
    by_id('draw').click()
    wait.until(lambda _: by_id('vertex-slider').get_property('value') == '4')
    by_id('accept-geometry').click()
    wait.until(lambda _: current_capture() == 'accepted' and by_id('geometry-tools').is_displayed())
    assert by_id('edit').get_attribute('aria-pressed') == 'true'
    with urlopen(items_url) as response:
        manual, = (item for item in json.load(response)['features']
                   if item['properties']['_review_manually_created'])
    assert manual['properties']['_review_state'] == 'reviewed'
    assert review_count('manual') == 1
    assert len(manual['geometry']['coordinates'][0]) == 5
    by_id('accept').click()
    wait.until(lambda _: current_capture() == 'pilot-target')
    assert by_id('geometry-vertices').get_attribute('aria-pressed') == 'true'
    by_id('geometry-handles').click()
    by_id('edit').click()
    browser.execute_script("localStorage.setItem('salabret.review.transformation', 'rotate')")
    browser.refresh()
    wait.until(lambda _: by_id('edit').is_enabled())
    by_id('edit').click()
    assert by_id('geometry-handles').get_attribute('aria-pressed') == 'true'
    assert browser.find_element(By.CSS_SELECTOR, '.geometry-handle-ne').is_displayed()
    assert browser.find_element(By.CSS_SELECTOR, '.geometry-handle-rotate').is_displayed()
    by_id('edit').click()
    by_id('edit').click()
    assert by_id('geometry-handles').get_attribute('aria-pressed') == 'true'

    bulk = [
        {
            'type': 'Feature',
            'id': f'bulk-{index}',
            'geometry': {'type': 'Polygon', 'coordinates': [[
                [x, 4549990], [x + 14, 4549990], [x + 11, 4550004], [x, 4550004], [x, 4549990],
            ]]},
            'properties': {'representative_prompt_model': 'bulk-fixture'},
        }
        for index, x in enumerate((349970, 350030))
    ]
    with urlopen(Request(
        items_url + '/import',
        json.dumps({'source_crs': 'EPSG:25831', 'geojson': {
            'type': 'FeatureCollection', 'features': bulk,
        }}).encode(),
        {'Content-Type': 'application/json'},
    )) as response:
        assert response.status == 201
    with urlopen(Request(
        items_url + '/bulk-1/accept', b'{"version": 1}', {'Content-Type': 'application/json'},
    )) as response:
        assert response.status == 200
    by_id('edit').click()
    browser.refresh()
    wait.until(lambda _: by_id('edit').is_enabled())
    Select(by_id('model-filter')).select_by_value('bulk-fixture')
    Select(by_id('status-filter')).select_by_value('all')
    by_id('fit-coverage').click()
    by_id('edit').click()
    assert by_id('multi-select').is_enabled() and by_id('box-select').is_enabled()

    def bulk_paths() -> list:
        return browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask')

    def begin_multi() -> None:
        wait.until(lambda _: by_id('selection-count').get_property('textContent') == '2 seleccionades')
        assert by_id('geometry-title').text == 'Ajusta 2 captures'
        for control in ('geometry-vertices', 'geometry-handles',
                        'mirror-geometry', 'split-geometry', 'vertex-slider', 'geometry-pilot'):
            assert by_id(control).is_displayed() and not by_id(control).is_enabled()
        assert not browser.find_elements(By.CSS_SELECTOR, '.geometry-handle-center')
        assert shape_buttons()['rectangle'].is_enabled()

    other, = browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask:not(.review-mask-active)')
    ActionChains(browser).key_down(Keys.CONTROL).click(other).key_up(Keys.CONTROL).perform()
    begin_multi()
    assert by_id('save-group-geometry').is_displayed() and not by_id('save-group-geometry').is_enabled()
    bulk_paths()[0].click()
    wait.until(lambda _: by_id('geometry-handles').is_enabled())
    assert browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center').is_displayed()

    by_id('multi-select').click()
    other, = browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask:not(.review-mask-active)')
    other.click()
    begin_multi()
    by_id('multi-select').click()
    ActionChains(browser).move_to_element_with_offset(by_id('map'), 0, -85).click().perform()
    wait.until(lambda _: by_id('geometry-handles').is_enabled())

    box = browser.execute_script("""
        const map = document.querySelector('#map').getBoundingClientRect();
        const paths = [...document.querySelectorAll('#map path.review-mask')]
            .map(path => path.getBoundingClientRect());
        const x = map.left + map.width / 2, y = map.top + map.height / 2;
        return [
            Math.floor(Math.min(...paths.map(r => r.left)) - x - 8),
            Math.floor(Math.min(...paths.map(r => r.top)) - y - 8),
            Math.ceil(Math.max(...paths.map(r => r.right)) - x + 8),
            Math.ceil(Math.max(...paths.map(r => r.bottom)) - y + 8),
        ];
    """)
    by_id('box-select').click()
    actions = ActionChains(browser)
    actions.move_to_element_with_offset(by_id('map'), *box[:2]).click_and_hold()
    actions.move_to_element_with_offset(by_id('map'), *box[2:]).release().perform()
    begin_multi()
    before = sorted(path.get_dom_attribute('d') for path in bulk_paths())
    set_margin(2)
    shape_buttons()['rectangle'].click()
    wait.until(lambda _: by_id('shape-preview').text == 'Rectangle + 2 px · 2 captures')
    assert all(path.get_dom_attribute('d') not in before for path in bulk_paths())
    assert 'conservats en aquesta pestanya' in by_id('review-save-status').text
    ActionChains(browser).move_to_element_with_offset(by_id('map'), 0, -85).click().perform()
    begin_multi()
    click_geometry_action('undo-geometry')
    assert sorted(path.get_dom_attribute('d') for path in bulk_paths()) == before
    by_id('split-view').click()
    Select(by_id('overview-scale')).select_by_value('1')

    def widths(map_id: str) -> list[int]:
        return sorted(round(path.rect['width']) for path in browser.find_elements(
            By.CSS_SELECTOR, f'#{map_id} path.review-mask',
        ))

    wait.until(lambda _: len(widths('overview-map')) == 2 and widths('overview-map') == widths('map'))
    reference_widths = widths('overview-map')
    shape_buttons()['rectangle'].click()
    wait.until(lambda _: by_id('save-group-geometry').is_enabled())
    assert by_id('review-save').text == 'Sincronitza ara'
    by_id('multi-select').click()
    by_id('save-group-geometry').click()
    wait.until(lambda _: 'Geometries desades' in by_id('geometry-feedback').text)
    assert widths('overview-map') == reference_widths
    assert all(edited > original for edited, original in zip(widths('map'), reference_widths))
    with urlopen(items_url) as response:
        changed = {item['id']: item['properties'] for item in json.load(response)['features']
                   if item['id'].startswith('bulk-')}
    assert all(properties['_review_geometry_edited'] for properties in changed.values())
    assert (changed['bulk-0']['_review_version'], changed['bulk-0']['_review_state']) == (2, 'reviewed')
    assert (changed['bulk-1']['_review_version'], changed['bulk-1']['_review_state']) == (3, 'reviewed')
    assert review_count('edited') == 2 and review_count('accepted') == 0
    by_id('fit-current').click()
    bulk_paths()[0].click()
    wait.until(lambda _: by_id('geometry-handles').is_enabled())
    assert not by_id('save-group-geometry').is_displayed()
    assert browser.find_element(By.CSS_SELECTOR, '#map .geometry-handle-center').is_displayed()
    assert not browser.find_elements(By.CSS_SELECTOR, '#overview-map .geometry-handle-center')
    saved_path = active_path()
    browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center').send_keys(Keys.ARROW_RIGHT)
    wait.until(lambda _: active_path() != saved_path and by_id('undo-geometry').is_enabled())
    click_geometry_action('restore-geometry')
    assert active_path() == saved_path
    browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center').send_keys(Keys.ARROW_RIGHT)
    wait.until(lambda _: active_path() != saved_path)
    browser.refresh()
    wait.until(lambda _: 'Esborrany recuperat' in by_id('geometry-feedback').text
               and by_id('restore-geometry').is_enabled())
    recovered_path = active_path()
    click_geometry_action('restore-geometry')
    assert active_path() != recovered_path
    wait.until(lambda _: by_id('review-save-status').text == 'Tot desat')
    print('OK: edició múltiple, marge, desfer, desament i sincronització')

    with urlopen(Request(
        items_url + '/import',
        json.dumps({'source_crs': 'EPSG:25831', 'geojson': {
            'type': 'FeatureCollection', 'features': [{**bulk[0], 'id': 'pendent-equip'}],
        }}).encode(),
        {'Content-Type': 'application/json'},
    )) as response:
        assert response.status == 201
    exercise_named_review(browser)


def exercise_named_review(browser: webdriver.Chrome) -> None:
    """Observe a round, join it as patron and protect an in-progress draft from reassignment."""
    project = 'http://web:8000/projects?project=calada-local'
    wait = WebDriverWait(browser, 30)
    by_id = lambda name: browser.find_element(By.ID, name)

    def open_plan() -> None:
        button = wait.until(lambda _: by_id('open-review-plan') if by_id('open-review-plan').is_enabled() else None)
        browser.execute_script("arguments[0].scrollIntoView({block:'center'})", button)
        button.click()

    browser.get(project)
    wait.until(lambda _: by_id('open-people').is_displayed())
    by_id('open-people').click()
    wait.until(lambda _: by_id('assign-roles').is_displayed() and not by_id('people-form').get_property('inert'))
    by_id('assign-roles').click()
    panel = by_id('crew-roles')
    name = panel.find_element(By.CSS_SELECTOR, '.crew-name')
    name.clear()
    name.send_keys('Beni')
    panel.find_element(By.XPATH, './button').click()
    panel.find_elements(By.CSS_SELECTOR, '.crew-name')[-1].send_keys('Toni')
    by_id('team-save').click()
    wait.until(lambda _: 'Perfils desats' in by_id('team-message').text)
    open_plan()
    roster = by_id('review-strategy-roster')
    wait.until(lambda _: 'Toni · Pescador' in roster.text and 'Beni · Patró' in roster.text)
    Select(by_id('review-strategy-select')).select_by_visible_text('A estall')
    roster.find_elements(By.TAG_NAME, 'input')[-1].click()
    by_id('review-strategy-start').click()
    wait.until(lambda _: 'Toni · Pescador' in by_id('campaign-review-roster').text)
    by_id('campaign-review-map').click()
    wait.until(lambda _: '/review?' in browser.current_url and 'només consulta' in by_id('state').text)
    assert not by_id('accept').is_enabled() and not by_id('edit').is_enabled()
    assert not by_id('reviewer-menu').is_displayed()
    Select(by_id('model-filter')).select_by_value('bulk-fixture')
    assert not by_id('omit-model').is_enabled()

    browser.get(project)
    open_plan()
    wait.until(lambda _: by_id('campaign-review-profile').is_displayed())
    people = by_id('campaign-review-people')
    Select(people.find_element(By.NAME, 'member')).select_by_visible_text('Beni · Patró')
    people.find_element(By.CSS_SELECTOR, '[type=submit]').click()
    wait.until(lambda _: 'Beni · Patró' in by_id('campaign-review-roster').text)
    by_id('campaign-review-map').click()
    wait.until(lambda _: '/review?' in browser.current_url and by_id('accept').is_enabled() and by_id('edit').is_enabled())
    assert not by_id('reviewer-menu').is_displayed()
    by_id('edit').click()
    by_id('new-capture').click()
    wait.until(lambda _: 'provisionals' in by_id('review-save-status').text)
    by_id('open-people').click()
    wait.until(lambda _: by_id('crew-roles').is_displayed())
    Select(by_id('crew-roles').find_elements(By.CSS_SELECTOR, '.crew-role')[-1]).select_by_visible_text('Patró')
    by_id('team-save').click()
    wait.until(lambda _: 'abans de canviar el Patró' in by_id('team-message').text)
    assert by_id('session-summary').text == 'Patró: Beni'
    by_id('open-people').click()
    by_id('edit').click()
    print('OK: el Patró consulta, s’incorpora a la ronda i conserva l’autoria de l’esborrany')


def exercise_portable_calada(browser: webdriver.Chrome) -> None:
    """The review can open its recorded run without an editable project."""
    project_url = 'http://web:8000'
    with urlopen(f'{project_url}/api/control/catalog') as response:
        catalog = json.load(response)
    workspace = next(run['workspace_id'] for run in catalog['external_workspaces']
                     if run['run_id'] == 'calada-portatil')
    browser.get(f'{project_url}/review?workspace={workspace}')
    wait = WebDriverWait(browser, 30)
    execution = browser.find_element(By.ID, 'execution-link')
    wait.until(lambda _: '/segment?' in (execution.get_attribute('href') or ''))
    execution.click()
    wait.until(lambda _: 'Només lectura' in browser.find_element(By.TAG_NAME, 'main').text)
    assert 'Operadora del pilot' in browser.find_element(By.TAG_NAME, 'main').text
    assert not browser.find_elements(By.ID, 'project-form')
    review = browser.find_element(By.CSS_SELECTOR, 'a[data-stage=review]')
    wait.until(lambda _: workspace in (review.get_attribute('href') or ''))
    review.click()
    wait.until(lambda _: '/review?' in browser.current_url)
    by_id = lambda name: browser.find_element(By.ID, name)
    wait.until(lambda _: by_id('edit').is_enabled())
    by_id('reviewer-menu').click()
    for name in ('Ada', 'Bernat'):
        by_id('reviewer-open').click()
        by_id('reviewer-name').send_keys(name)
        by_id('reviewer-add').click()
        wait.until(lambda _: not by_id('reviewer-form').is_displayed() and by_id('reviewer').is_enabled())
    by_id('review-strategy').find_element(By.TAG_NAME, 'summary').click()
    assert Select(by_id('review-strategy-select')).first_selected_option.text == 'Individual repartida'
    strategies = Select(by_id('review-strategy-select'))
    assert len(strategies.options) == 4
    strategies.select_by_visible_text('A estall')
    by_id('review-strategy-size').clear()
    by_id('review-strategy-size').send_keys('1')
    for checkbox in by_id('review-strategy-roster').find_elements(By.TAG_NAME, 'input'):
        checkbox.click()
    by_id('review-strategy-start').click()
    wait.until(lambda _: not by_id('review-strategy-form').is_displayed()
               and by_id('reviewer').is_enabled())
    by_id('reviewer-dialog').find_element(By.CSS_SELECTOR, 'header button').click()
    assert by_id('counter').text == '4 pendents de 4 captures'
    assert not browser.find_elements(By.ID, 'claim-review-batch')
    wait.until(lambda _: by_id('current-id').text == 'lot-oest' and by_id('accept').is_enabled())
    by_id('reviewer-menu').click()
    Select(by_id('reviewer')).select_by_visible_text('Ada')
    wait.until(lambda _: by_id('current-id').text != 'lot-oest' and by_id('reviewer').is_enabled())
    by_id('reviewer-dialog').find_element(By.CSS_SELECTOR, 'header button').click()
    wait.until(lambda _: by_id('current-id').text == 'lot-est' and by_id('accept').is_enabled())
    assert len(browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask')) == 4
    by_id('goto-input').send_keys('lot-oest', Keys.ENTER)
    wait.until(lambda _: by_id('current-id').text == 'lot-oest' and not by_id('accept').is_enabled())
    by_id('goto-input').clear()
    by_id('goto-input').send_keys('lot-est', Keys.ENTER)
    wait.until(lambda _: by_id('current-id').text == 'lot-est' and by_id('accept').is_enabled())
    by_id('accept').click()
    wait.until(lambda _: by_id('current-id').text == 'lot-seguent' and by_id('accept').is_enabled())
    assert by_id('counter').text == '3 pendents de 4 captures'
    Select(by_id('status-filter')).select_by_value('accepted')
    wait.until(lambda _: by_id('current-id').text == 'lot-est')
    Select(by_id('status-filter')).select_by_value('all')
    assert not by_id('draw').is_displayed() and not by_id('new-capture').is_displayed()
    by_id('goto-input').clear()
    by_id('goto-input').send_keys('lot-seguent', Keys.ENTER)
    wait.until(lambda _: by_id('current-id').text == 'lot-seguent' and by_id('edit').is_enabled())
    by_id('edit').click()
    margin = by_id('geometry-pilot-pixels')
    margin.send_keys(Keys.CONTROL, 'a')
    margin.send_keys('2', Keys.TAB)
    rectangle = wait.until(
        lambda _: browser.find_element(By.CSS_SELECTOR, '#reshape-tools [data-shape="rectangle"]')
    )
    rectangle.click()
    wait.until(lambda _: by_id('shape-preview').text == 'Rectangle + 2 px'
               and by_id('geometry-pilot').is_enabled())
    by_id('geometry-pilot').click()
    assert rectangle.get_attribute('aria-pressed') == 'true'
    def provisional_contour() -> str | None:
        return browser.execute_script("""
            const prefix = `salabret:draft:${arguments[0]}:masks:`;
            const key = Object.keys(sessionStorage).find(key => key.startsWith(prefix));
            return key ? JSON.parse(sessionStorage.getItem(key)).step.layers[0].geometry : null;
        """, workspace)

    edited_contour = provisional_contour()
    assert edited_contour
    by_id('new-capture').click()
    assert by_id('geometry-title').text == 'Crea una captura'
    assert by_id('accept').is_enabled() and by_id('accept-geometry').is_displayed()
    by_id('cancel-geometry').click()
    assert provisional_contour() == edited_contour

    by_id('trim-capture').click()
    draft = lambda: browser.find_element(By.CSS_SELECTOR, '#map path.review-draft')
    assert provisional_contour() == edited_contour
    by_id('fit-current').click()
    browser.find_element(By.CSS_SELECTOR, '#map .leaflet-control-zoom-out').click()
    wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '#map .leaflet-zoom-anim'))
    x, top, bottom = browser.execute_script("""
        const map = arguments[0].getBoundingClientRect();
        const draft = arguments[1].getBoundingClientRect();
        return [
          Math.floor((draft.left + draft.right - map.left - map.right) / 2),
          Math.floor(draft.top - (map.top + map.bottom) / 2 - 12),
          Math.ceil(draft.bottom - (map.top + map.bottom) / 2 + 12)
        ];
    """, by_id('map'), draft())
    for y in (top, bottom):
        ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).click().perform()
    ActionChains(browser).move_to_element_with_offset(by_id('map'), x, bottom).context_click().perform()
    wait.until(lambda _: '2 peces' in by_id('geometry-feedback').text and by_id('accept').is_enabled())
    by_id('accept').click()
    wait.until(lambda _: by_id('counter').get_property('textContent') == '3 pendents de 5 captures'
               and by_id('accept').is_enabled())
    assert by_id('current-id').get_property('textContent') == 'lot-seguent'
    assert provisional_contour() == edited_contour

    by_id('geometry-freehand').click()
    assert 'Marca els vèrtexs' in by_id('geometry-hint').text
    for x, y in ((-40, -30), (40, -30), (40, 30), (-40, -30)):
        ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).click().perform()
    wait.until(lambda _: by_id('accept-geometry').is_enabled())
    assert by_id('vertex-slider').get_attribute('max') == '3'
    by_id('accept-geometry').click()
    wait.until(lambda _: by_id('counter').get_property('textContent') == '3 pendents de 6 captures'
               and by_id('accept').is_enabled())
    assert provisional_contour() == edited_contour
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items') as response:
        captures = json.load(response)['features']
    created = [item for item in captures if item['properties']['_review_manually_created']]
    assert len(created) == 2
    assert {item['properties']['_review_state'] for item in created} == {'reviewed'}
    assert {item['properties']['created_from_review_item_id'] for item in created} == {'lot-seguent'}
    original, = (item for item in captures if item['id'] == 'lot-seguent')
    assert original['properties']['_review_version'] == 1

    assert by_id('accept').is_enabled() and by_id('accept-geometry').is_displayed()
    by_id('accept-geometry').click()
    wait.until(lambda _: by_id('counter').get_property('textContent') == '2 pendents de 6 captures'
               and by_id('current-id').get_property('textContent') == 'lot-final'
               and by_id('edit').get_attribute('aria-pressed') == 'true'
               and by_id('shape-preview').text == 'Rectangle + 2 px'
               and by_id('accept').is_enabled())
    assert by_id('geometry-action').is_displayed()
    assert by_id('geometry-pilot').get_attribute('aria-pressed') == 'true'
    assert rectangle.get_attribute('aria-pressed') == 'true'
    assert margin.get_property('value') == '2'
    assert by_id('remove').is_enabled() and by_id('doubt').is_enabled()
    if by_id('geometry-handles').get_attribute('aria-pressed') != 'true':
        by_id('geometry-handles').click()
    center_handle = wait.until(
        lambda _: browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center')
    )
    center_handle.send_keys(Keys.ARROW_RIGHT)
    wait.until(lambda _: by_id('undo-geometry').is_enabled())
    by_id('accept').click()
    wait.until(lambda _: by_id('counter').get_property('textContent') == '1 pendent de 6 captures'
               and not browser.find_elements(By.CSS_SELECTOR, '.geometry-handle-center'))
    assert not by_id('geometry-action').is_displayed()
    print('OK: A estall accepta captures noves, reprén l’edició i conserva el pilot entre captures')

    def go_to_capture(name: str) -> None:
        by_id('work-tab').click()
        field = by_id('goto-input')
        field.clear()
        field.send_keys(name, Keys.ENTER)
        wait.until(lambda _: by_id('current-id').get_property('textContent') == name)

    def nudge_reviewed_capture() -> None:
        if by_id('geometry-handles').get_attribute('aria-pressed') != 'true':
            by_id('geometry-handles').click()
        browser.find_element(By.CSS_SELECTOR, '.geometry-handle-center').send_keys(Keys.ARROW_RIGHT)
        assert by_id('undo-geometry').is_enabled()

    go_to_capture('lot-seguent')
    assert by_id('accept').is_enabled() and by_id('remove').is_enabled()
    by_id('edit').click()
    nudge_reviewed_capture()
    by_id('accept-geometry').click()
    wait.until(lambda _: by_id('accept').is_enabled() and by_id('edit').get_attribute('aria-pressed') == 'false')
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items/lot-seguent') as response:
        assert json.load(response)['properties']['_review_version'] == 3
    by_id('remove').click()
    by_id('remove-confirm').click()
    wait.until(lambda _: by_id('state').get_property('textContent') == 'Descartada per tu'
               and by_id('accept').is_enabled())
    by_id('accept').click()
    wait.until(lambda _: by_id('state').get_property('textContent') == 'Acceptada per tu'
               and by_id('accept').is_enabled())

    by_id('edit').click()
    nudge_reviewed_capture()
    go_to_capture('lot-seguent')
    by_id('next').click()
    assert by_id('draft-navigation').is_displayed()
    by_id('skip-draft-navigation').click()
    by_id('leave-draft').click()
    assert not by_id('draft-navigation').is_displayed()
    go_to_capture('lot-seguent')
    by_id('actions-tab').click()
    nudge_reviewed_capture()
    by_id('next').click()
    assert by_id('current-id').get_property('textContent') != 'lot-seguent'
    assert not by_id('draft-navigation').is_displayed()
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items/lot-seguent') as response:
        assert json.load(response)['properties']['_review_version'] == 5
    browser.execute_script("localStorage.removeItem('salabret.review.skip-draft-navigation')")
    print('OK: A estall permet corregir decisions pròpies i avisa abans de descartar esborranys')

    go_to_capture('lot-seguent')
    by_id('actions-tab').click()
    by_id('fit-current').click()
    browser.find_element(By.CSS_SELECTOR, '#map .leaflet-control-zoom-out').click()
    wait.until(lambda _: not browser.find_elements(By.CSS_SELECTOR, '#map .leaflet-zoom-anim'))
    nudge_reviewed_capture()
    original_draft = provisional_contour()
    by_id('duplicate-capture').click()
    ActionChains(browser).move_to_element_with_offset(by_id('map'), 125, -64).click().perform()
    wait.until(lambda _: by_id('geometry-title').text == 'Ajusta 2 captures' and by_id('accept').is_enabled())
    assert provisional_contour() == original_draft
    by_id('geometry-title').send_keys(Keys.CONTROL, 'c')
    for total, x, y in ((3, -120, 55), (4, 125, 64)):
        ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).perform()
        by_id('geometry-title').send_keys(Keys.CONTROL, 'v')
        wait.until(lambda _: by_id('geometry-title').text == f'Ajusta {total} captures'
                   and by_id('accept').is_enabled())
        assert browser.execute_script("""
            const map = arguments[0].getBoundingClientRect();
            return [...document.querySelectorAll('#map path.review-mask-selected')].some(path => {
              const rect = path.getBoundingClientRect();
              return Math.abs((rect.left + rect.right - map.left - map.right)/2 - arguments[1]) < 3
                && Math.abs((rect.top + rect.bottom - map.top - map.bottom)/2 - arguments[2]) < 3;
            });
        """, by_id('map'), x, y)
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items') as response:
        copies = json.load(response)['features'][-3:]
    assert all(feature['properties']['_review_state'] == 'pending' for feature in copies)
    assert all(feature['properties']['created_from_review_item_id'] == 'lot-seguent' for feature in copies)
    browser.find_element(By.CSS_SELECTOR, '#map path.review-mask-active').click()
    wait.until(lambda _: by_id('geometry-title').text == 'Ajusta la captura')
    assert provisional_contour() == original_draft
    assert not by_id('draft-navigation').is_displayed()
    by_id('undo-geometry').click()
    for x, y in ((125, -64), (-120, 55), (125, 64)):
        ActionChains(browser).move_to_element_with_offset(by_id('map'), x, y).perform()
        ActionChains(browser).key_down(Keys.CONTROL).click().key_up(Keys.CONTROL).perform()
    wait.until(lambda _: by_id('geometry-title').text == 'Ajusta 4 captures')
    # The earlier copies now follow this new one in the queue. Reloading must
    # keep each provisional contour attached to the same capture.
    by_id('duplicate-capture').click()
    ActionChains(browser).move_to_element_with_offset(by_id('map'), -120, -64).click().perform()
    wait.until(lambda _: by_id('geometry-title').text == 'Ajusta 5 captures' and by_id('accept').is_enabled())
    browser.find_element(By.CSS_SELECTOR, '#reshape-tools [data-shape="rectangle"]').click()
    wait.until(lambda _: by_id('undo-geometry').is_enabled() and by_id('accept').is_enabled())

    def group_contours() -> dict[str, str]:
        return browser.execute_script("""
            const key = Object.keys(sessionStorage).find(key => key.startsWith(`salabret:draft:${arguments[0]}:masks:`));
            const {targets, step} = JSON.parse(sessionStorage.getItem(key));
            return Object.fromEntries(targets.map(({id}, i) => [id, step.layers[i].geometry]));
        """, workspace)

    contours = group_contours()
    assert len(set(contours.values())) == 5
    browser.refresh()
    wait.until(lambda _: 'Esborrany recuperat' in by_id('geometry-feedback').text and by_id('accept').is_enabled())
    assert group_contours() == contours
    by_id('undo-geometry').click()
    by_id('accept').click()
    wait.until(lambda _: by_id('counter').get_property('textContent') == '1 pendent de 10 captures'
               and by_id('accept').is_enabled())
    with urlopen(f'{project_url}/api/workspaces/{workspace}/collections/masks/items') as response:
        saved = json.load(response)['features'][-4:]
    assert all(feature['properties']['_review_state'] == 'reviewed' for feature in saved)
    assert len(browser.find_elements(By.CSS_SELECTOR, '#map path.review-mask[fill="#0072b2"]')) >= 4
    print('OK: Duplica i Ctrl+V centren còpies pendents, conserven el contorn i accepten el grup')


if __name__ == '__main__':
    options = webdriver.ChromeOptions()
    options.add_argument('--headless')
    options.add_argument('--no-sandbox')
    with webdriver.Chrome(options=options) as driver:
        try:
            exercise(driver)
            exercise_mask_metadata(driver)
            exercise_portable_calada(driver)
        except Exception:
            driver.save_screenshot('/captures/error.png')
            raise
