"""Exercise the complete first view with real saves, preflights and a local preparation."""

import json
import tempfile
from pathlib import Path
from urllib.request import urlopen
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
    about = by_id('about-dialog'); assert about.is_displayed() and about.find_element(By.TAG_NAME,'img').size['width'] >= 96
    assert not browser.find_elements(By.CSS_SELECTOR,'.suite-header img')
    Select(about.find_element(By.TAG_NAME,'select')).select_by_value('light'); wait.until(lambda _: lightness(field('vocabulary_negative_labels')) > 180)
    Select(about.find_element(By.TAG_NAME,'select')).select_by_value('system'); assert dark_chrome()
    by_id('about-title').click(); assert about.is_displayed()
    ActionChains(browser).move_to_element_with_offset(about,-int(about.size['width']/2)-5,0).click().perform()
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

    def guide_drawer(view: str) -> None:
        browser.set_window_size(820,768); by_id('open-guide').click()
        assert view in by_id('workspace-guide').get_attribute('aria-label')
        by_id('open-guide').click()
        wait.until(lambda _: not by_id('workspace-guide').is_displayed() and by_id('open-guide').get_attribute('aria-expanded') == 'false')
        assert browser.switch_to.active_element == by_id('open-guide')
        browser.set_window_size(1366,768)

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
    assert not by_id('region-background').find_elements(By.TAG_NAME,'img')
    assert by_id('region-native-crs').text == 'EPSG:25831'
    by_id('accept-seed-selection').click()
    assert 'quatre límits' in by_id('seed-selection-message').text
    wait.until(lambda _: by_id('region-fit-layer').is_enabled())
    by_id('region-fit-layer').click()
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
    assert by_id('flow-export').get_attribute('aria-disabled') == 'true'
    by_id('segment-open-review').click()
    wait.until(lambda _: by_id('execution-link').get_attribute('href') and 'calada=resultat-fixture' in by_id('execution-link').get_attribute('href'))
    assert not browser.find_elements(By.CSS_SELECTOR,'.guide-dock,.tool-ribbon')
    by_id('open-guide').click(); assert 'Revisió' in by_id('workspace-guide').get_attribute('aria-label'); close_dialog('workspace-guide')
    assert dark_chrome() and by_id('status-calada-name').text == 'Resultat sintètic'
    by_id('execution-link').click()
    wait.until(lambda _: by_id('calada-select').get_attribute('value') == 'resultat-fixture' and by_id('segment-open-analysis').get_attribute('href'))
    by_id('segment-open-analysis').click(); wait.until(lambda _: by_id('metrics').text.strip())
    wait.until(lambda _: by_id('flow-export').get_attribute('href'))
    assert dark_chrome() and by_id('status-calada-name').text == 'Resultat sintètic'
    assert browser.find_element(By.CLASS_NAME,'guide-dock').is_displayed()
    guide_drawer('Anàlisi')
    screenshot('analisi-calades'); by_id('flow-export').click()
    wait.until(lambda _: by_id('collection').get_attribute('value') == 'masks')
    assert by_id('export-actor').get_attribute('value') == 'Furtiu' and by_id('product').is_enabled()
    assert dark_chrome() and by_id('status-calada-name').text == 'Resultat sintètic'
    by_id('export-actor').clear(); by_id('export-actor').send_keys('Persona que exporta')
    guide_drawer('Exportació'); assert by_id('export-actor').get_attribute('value') == 'Persona que exporta'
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
        assert result['features'] == [] and result['salabret_export']['exported_by'] == 'Persona que exporta'
    by_id('pack').click()
    wait.until(lambda _: '.salabret' in by_id('location').text and 'Persona que exporta' in by_id('location').text)
    activity = json.load(urlopen(base+'/api/control/projects/calada-local/activity?limit=100'))['events']
    phase_events = [e for e in activity if e['action'] in ('launch', 'analyse', 'geojson', 'package')]
    assert {e['action'] for e in phase_events} == {'launch', 'analyse', 'geojson', 'package'}
    assert {e['session_id'] for e in phase_events} == {session_id}
    screenshot('exportacio-atribuida')
    browser.get(base + '/projects?project=calada-local')
    wait.until(lambda _: by_id('duplicate-project').is_displayed())
    wait.until(lambda _: 'Persona que exporta' in by_id('project-other-people').text and 'Segona execució' in by_id('project-other-people').text)
    by_id('activity-details').find_element(By.TAG_NAME,'summary').click()
    wait.until(lambda _: 'Paquet publicat' in by_id('activity-events').text and 'Anàlisi calculada' in by_id('activity-events').text)
    js('arguments[0].scrollIntoView({block:"start"})',by_id('activity-heading'))
    screenshot('sessions-per-fase')
    by_id('verify-inputs').find_element(By.XPATH,'ancestor::details/summary').click()
    Select(by_id('receipt-plan')).select_by_value('calada-2'); by_id('verify-inputs').click()
    wait.until(lambda _: 'Finestres RGB: 1.' in by_id('receipt-status').text and 'Empremtes comprovades' in by_id('activity-events').text)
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


if __name__ == '__main__':
    options = webdriver.ChromeOptions()
    options.add_argument('--headless')
    options.add_argument('--no-sandbox')
    with webdriver.Chrome(options=options) as driver:
        try:
            exercise(driver)
        except Exception:
            driver.save_screenshot('/captures/error.png')
            raise
