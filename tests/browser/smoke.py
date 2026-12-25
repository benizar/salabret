"""Exercise the two distinct editors and their state across navigations."""

import json
from urllib.request import urlopen

from selenium import webdriver
from selenium.webdriver.common.action_chains import ActionChains
from selenium.webdriver.common.by import By
from selenium.webdriver.common.keys import Keys
from selenium.webdriver.support.ui import Select, WebDriverWait

options = webdriver.ChromeOptions()
options.add_argument('--headless'); options.add_argument('--no-sandbox')
base = 'http://web:8000'
with webdriver.Chrome(options=options) as browser:
    wait = WebDriverWait(browser, 30)
    get = lambda id: browser.find_element(By.ID, id)
    field = lambda name: browser.find_element(By.NAME, name)
    browser.set_window_size(1920,1080)
    browser.get(base)
    wait.until(lambda _: field('name').get_attribute('value') == 'Pilot precarregat')
    assert '/projects' in browser.current_url and field('slug').get_attribute('value') == 'calada-local-2'
    assert not get('models-heading').is_displayed() and not get('validate-project').is_displayed()
    assert 'Fitxer seleccionat:' in get('context-resource-note').text and '1 registre a la capa' in get('context-resource-note').text
    assert get('plan-view-link').get_attribute('aria-disabled') == 'true'
    assert browser.execute_script('return new Set([...document.querySelectorAll(".source-cards h3 svg")].map(el=>getComputedStyle(el).color)).size') == 3
    assert get('actions-panel').is_displayed()
    assert not browser.find_elements(By.CSS_SELECTOR,'.suite-header .project-tools')
    assert get('save-project').find_element(By.XPATH, 'ancestor::aside').get_attribute('class') == 'tool-ribbon'
    assert browser.execute_script('''const r=s=>document.querySelector(s).getBoundingClientRect();return r('.tool-navigation').right < r('.about-trigger').left &&
        r('.tool-ribbon').right <= r('main').left+1 && r('main').right <= r('.actions-dock').left+1 &&
        r('.seed-section').top===r('.imagery-section').top && r('.imagery-section').top===r('.context-section').top''')
    assert get('open-guide').text == 'Ajuda' and browser.find_element(By.CLASS_NAME,'about-trigger').text == 'Quant a'
    assert not get('open-map-resources').is_displayed()
    for selector, delta in [('tool-ribbon',48),('actions-panel',-48)]:
        split = browser.find_element(By.CSS_SELECTOR,f'[role=separator][aria-controls="{selector}"]')
        before = get(selector).size['width']
        ActionChains(browser).move_to_element_with_offset(split,0,-int(split.size['height']/3)).click_and_hold().move_by_offset(delta,0).release().perform()
        assert get(selector).size['width'] >= before + 45
        split.send_keys(Keys.END); assert split.get_attribute('aria-valuenow') == split.get_attribute('aria-valuemax')
        split.send_keys(Keys.HOME); assert split.get_attribute('aria-valuenow') == split.get_attribute('aria-valuemin')
        ActionChains(browser).double_click(split).perform()
    get('open-guide').click(); assert get('guide-action').is_displayed() and not get('about-action').is_displayed()
    get('open-guide').click(); assert not get('guide-action').is_displayed()
    assert 'Tria una acció' in get('actions-panel').text
    get('import-project').click(); assert '.salabret.zip' in get('import-project-dialog').text
    get('cancel-import-project').click()
    for kind, filename in [('seeds','punts.gpkg'),('imagery','ortofoto.vrt'),('context','unitats.gpkg')]:
        get('browse-'+kind).click()
        wait.until(lambda _: next((e for e in get('spatial-entries').find_elements(By.TAG_NAME,'button') if filename in e.text),None)).click()
        wait.until(lambda _: get('spatial-inspection').is_displayed())
        if kind == 'seeds':
            assert get('spatial-layer').get_attribute('value') == 'punts'
        if kind == 'context':
            assert get('parcel-id').is_displayed()
            assert get('parcel-id').get_attribute('value') == 'provider_key'
            Select(get('context-role')).select_by_value('extent_local')
            assert get('parcel-id').get_attribute('value') == 'provider_key'
        get('use-spatial-dataset').click()
        wait.until(lambda _: not get('spatial-dialog').is_displayed())
    slug = field('slug').get_attribute('value')
    get('save-project').click(); wait.until(lambda _: '/segment?' in browser.current_url and get('project-state').text == 'Pla sense desar')
    record = lambda: next(p for p in json.load(urlopen(base+'/api/control/catalog'))['projects'] if p['slug'] == slug)
    assert record()['calades'] == [] and record()['team'] == []
    members = lambda: get('project-team').find_elements(By.CSS_SELECTOR,'tbody input')
    close_people = lambda: get('actions-panel').find_element(By.CLASS_NAME, 'actions-close').click()
    wait.until(lambda _: get('open-people').is_displayed())
    get('open-people').click()
    wait.until(lambda _: not get('people-form').get_property('inert'))
    get('team-add').click(); assert browser.switch_to.active_element == members()[0]
    members()[0].send_keys('Ada'); get('team-add').click(); members()[1].send_keys(' Ada ')
    get('team-save').click()
    assert 'ja figura' in members()[1].get_property('validationMessage')
    members()[1].clear(); members()[1].send_keys('Bernat'); get('team-save').click()
    wait.until(lambda _: 'desada' in get('team-message').text)
    assert record()['team'] == ['Ada','Bernat']
    close_people()
    get('project-view-link').click(); wait.until(lambda _: get('save-project').text == 'Campanya desada')
    assert not get('project-team').is_displayed()
    assert not get('save-project').is_enabled() and get('request-delete').is_enabled()
    get('open-people').click(); wait.until(lambda _: 'Furtiu' in get('session-summary').text)
    history = lambda: json.load(urlopen(f'{base}/api/control/projects/{slug}/activity'))
    observed, = history()['sessions']
    field('alias').send_keys('Observadora',Keys.ENTER); wait.until(lambda _: 'Observadora' in get('session-summary').text)
    assert browser.switch_to.active_element == field('alias')
    close_people()
    browser.refresh(); wait.until(lambda _: get('open-people').is_displayed())
    get('open-people').click(); wait.until(lambda _: 'Observadora' in get('session-summary').text)
    wait.until(lambda _: len(members()) == 2)
    assert [i.get_attribute('value') for i in members()] == ['Ada','Bernat']
    close_people()
    assert [s['id'] for s in history()['sessions']] == [observed['id']]
    get('open-journal').click()
    wait.until(lambda _: get('journal-receipts').is_displayed())
    get('journal-receipts').click(); get('verify-inputs').click()
    wait.until(lambda _: 'Vectors verificats: 2 · Inventaris VRT: 1 · Finestres RGB: 0' in get('receipt-status').text)
    assert {dt.text for dt in get('receipt-digests').find_elements(By.TAG_NAME,'dt')} == {'punts.gpkg','unitats.gpkg','ortofoto.vrt'}
    close_people()
    assert not get('save-project').is_enabled()
    assert browser.execute_script('return arguments[0].getBoundingClientRect().top > arguments[1].getBoundingClientRect().bottom+10', get('request-delete'), get('duplicate-project'))
    browser.save_screenshot('/captures/projecte-desat.png')
    assert len(get('project-team').find_elements(By.CSS_SELECTOR,'thead th')) == 1
    get('open-projects').click(); assert browser.switch_to.active_element == get('library-search')
    row = lambda ident: get('project-picker').find_element(By.CSS_SELECTOR,f'tr[data-project="{ident}"]')
    assert 'Tota la capa' in row(slug).text and 'Sense pla desat' in row(slug).text
    assert 'Persones: Ada · Bernat' in row(slug).text
    assert 'punts.gpkg' in row(slug).text and 'unitats.gpkg' in row(slug).text
    browser.save_screenshot('/captures/biblioteca.png')
    browser.set_window_size(390,820)
    assert browser.execute_script('return arguments[0].scrollWidth<=arguments[0].clientWidth+1',get('project-picker'))
    browser.save_screenshot('/captures/biblioteca-390.png'); browser.set_window_size(1920,1080)
    get('library-search').send_keys('cap-coincidencia'); assert get('library-empty').is_displayed()
    get('library-search').send_keys(Keys.CONTROL,'a',Keys.NULL,Keys.BACKSPACE)
    wait.until(lambda _: row('calada-local').is_displayed()); row('calada-local').find_element(By.CSS_SELECTOR,'td[data-source=seeds]').click()
    wait.until(lambda _: not get('project-picker').is_displayed() and field('slug').get_attribute('value') == 'calada-local')
    get('open-projects').click(); get('library-search').send_keys(slug)
    row(slug).find_element(By.TAG_NAME,'button').send_keys(Keys.ENTER)
    wait.until(lambda _: not get('project-picker').is_displayed() and field('slug').get_attribute('value') == slug)
    get('open-people').click(); wait.until(lambda _: 'Furtiu' in get('session-summary').text); close_people()
    new, old = history()['sessions']
    assert new['id'] != observed['id'] == old['id'] and old['ended_at'] is not None
    get('package-project').click(); wait.until(lambda _: 'Límit del paquet' in get('backup-options').text)
    get('package-dialog').find_element(By.CSS_SELECTOR,'form[method=dialog] button').click()
    field('name').send_keys(' editable'); assert get('save-project').text == 'Desa campanya' and get('save-project').is_enabled()
    get('save-project').click()
    wait.until(lambda _: get('project-state').text == 'Pla sense desar')
    assert not field('name').is_displayed() and not get('browse-seeds').is_displayed()
    assert not get('import-project').is_displayed() and not get('new-project').is_displayed()
    get('open-guide').click()
    wait.until(lambda _: 'Mostra i regió' in get('guide-action').text)
    get('open-guide').click()
    pos, neg = field('vocabulary_positive_labels'), field('vocabulary_negative_labels')
    assert {'solar panel','photovoltaic panel','solar panel array'} <= set(pos.get_attribute('value').splitlines())
    browser.execute_script('arguments[0].scrollIntoView({block:"center"})',pos)
    browser.save_screenshot('/captures/pla-fotovoltaic.png')
    neg.send_keys('\ncustom roof'); Select(get('vocabulary-preset')).select_by_value('photovoltaic')
    get('merge-vocabulary').click(); assert 'custom roof' in neg.get_attribute('value')
    get('validate-project').click(); wait.until(lambda _: get('project-state').text == 'Esborrany comprovat')
    assert not record()['calades'] and not get('execute-project').is_enabled()
    get('save-plan').click(); wait.until(lambda _: get('execute-project').is_enabled())
    assert len(record()['calades']) == 1 and record()['data_locked']
    assert record()['calades'][0]['selection']['count'] is None
    for width in [1920,1366,900,390,320]:
        browser.set_window_size(width,820)
        if width <= 1200:
            get('open-guide').click(); assert get('guide-action').is_displayed() and 'Execució' in get('guide-action').text
            wait.until(lambda _: browser.execute_script('return arguments[0].getBoundingClientRect().right<=innerWidth+1',get('guide-action')))
            if width == 390: browser.save_screenshot('/captures/guia-lateral-390.png')
            if width == 320:
                get('open-guide').click()
            else:
                browser.switch_to.active_element.send_keys(Keys.ESCAPE)
            wait.until(lambda _: not get('guide-action').is_displayed()); assert browser.switch_to.active_element == get('open-guide')
        else:
            assert get('actions-panel').is_displayed() and get('open-guide').get_attribute('aria-expanded') == 'false'
        assert browser.execute_script('return document.documentElement.scrollWidth <= innerWidth+1')
    get('project-view-link').click(); wait.until(lambda _: 'només lectura' in get('project-state').text)
    assert not get('browse-seeds').is_enabled() and not field('name').is_enabled()
    get('open-people').click()
    wait.until(lambda _: len(members()) == 2 and not get('people-form').get_property('inert'))
    assert get('team-add').is_enabled()
    get('assign-roles').click()
    roles = lambda: get('crew-roles').find_elements(By.CSS_SELECTOR, '.crew-role')
    assert [r.get_attribute('value') for r in roles()] == ['patron', 'fisher']
    Select(roles()[1]).select_by_value('patron')
    get('team-save').click()
    wait.until(lambda _: 'Perfils desats' in get('team-message').text)
    assert get('session-summary').text == 'Patró: Bernat' and not get('session-form').is_displayed()
    close_people()
    get('view-imagery-resource').click(); assert 'PANTENA.json' in get('resource-detail-dialog').text
    get('close-resource-detail').click()
    get('duplicate-project').click(); get('duplicate-form').find_element(By.CSS_SELECTOR,'[type=submit]').click()
    wait.until(lambda _: field('slug').get_attribute('value') == slug+'-variant' and field('name').is_enabled())
    assert get('browse-imagery').is_enabled() and get('request-delete').is_enabled()
    get('new-project').click(); assert not field('name').get_attribute('value') and not field('source_path').get_attribute('value')
    field('name').send_keys('Esborrany temporal')
    get('use-crew').click()
    names = lambda: get('new-crew-roles').find_elements(By.CSS_SELECTOR, '.crew-name')
    names()[0].send_keys('Beni')
    get('new-crew-roles').find_element(By.XPATH, './button').click()
    names()[1].send_keys('Lluís')
    for id in ('plan-view-link','segment-open-review','segment-open-analysis','flow-export'):
        assert get(id).get_attribute('aria-disabled') == 'true'; get(id).click()
        assert '/projects' in browser.current_url
    browser.refresh(); wait.until(lambda _: field('name').get_attribute('value') == 'Esborrany temporal')
    assert [entry.get_attribute('value') for entry in names()] == ['Beni', 'Lluís']
    assert get('use-crew').is_selected() and names()[1].is_displayed()
    print('OK: rols de campanya, canvi de Patró i recuperació del nou equip')
    print('OK: projecte sense plans, fonts editables, comprovació sense execució, bloqueig, clon i guia responsive')
