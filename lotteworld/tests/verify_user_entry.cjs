/* 실제 시연 서버의 Magic Pass 모바일 코스를 확인한다. */
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const root = path.resolve(__dirname, '..');

async function startServer() {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'magic-pass-mobile-'));
  const config = JSON.parse(await fs.readFile(path.join(root, 'configs/continuous.json'), 'utf8'));
  const fixture = path.join(directory, 'continuous.json');
  await fs.writeFile(fixture, JSON.stringify({...config, initial_people: 0, target_people: 1, time_scale: 24}));
  const server = spawn(process.env.PYTHON || (process.platform === 'win32' ? 'python' : 'python3'),
    ['-B', '-m', 'lotteworld_sim.server', '--port', '0', '--no-reload', '--config', fixture],
    {cwd: root, windowsHide: true});
  const exited = new Promise(resolve => server.once('close', resolve));
  async function close() {
    server.kill();
    await exited;
    await fs.rm(directory, {recursive: true, force: true});
  }
  try {
    const url = await new Promise((resolve, reject) => {
      let errors = '';
      const timeout = setTimeout(() => reject(new Error('시연 서버 시작 시간 초과')), 30000);
      server.stdout.on('data', chunk => {
        const match = String(chunk).match(/http:\/\/127\.0\.0\.1:\d+/);
        if (match) { clearTimeout(timeout); resolve(match[0]); }
      });
      server.stderr.on('data', chunk => { errors += chunk; });
      server.once('error', error => { clearTimeout(timeout); reject(error); });
      server.once('exit', code => { clearTimeout(timeout); reject(new Error(`서버 종료 ${code}: ${errors}`)); });
    });
    return {url, close};
  } catch (error) {
    await close();
    throw error;
  }
}

async function fit(page, stage, action, {allowVerticalScroll = false} = {}) {
  await page.locator('#' + stage).waitFor();
  const result = await page.evaluate(({stage, action}) => {
    const button = document.querySelector(action);
    const rect = button.getBoundingClientRect();
    return {
      stageVisible: !document.getElementById(stage).hidden,
      horizontalScroll: document.documentElement.scrollWidth - innerWidth,
      verticalScroll: document.documentElement.scrollHeight - innerHeight,
      buttonVisible: rect.top >= 0 && rect.bottom <= innerHeight + 1,
      targetHeight: rect.height,
    };
  }, {stage, action});
  assert.equal(result.stageVisible, true);
  assert.ok(result.horizontalScroll <= 1, `가로 넘침 ${result.horizontalScroll}px`);
  if (!allowVerticalScroll) assert.ok(result.verticalScroll <= 1, `${stage} 세로 넘침 ${result.verticalScroll}px`);
  assert.equal(result.buttonVisible, true, `${stage} 첫 화면에서 주요 버튼이 가려짐`);
  assert.ok(result.targetHeight >= 44, `${stage} 터치 대상 높이가 44px 미만`);
  return result;
}

async function main() {
  const fixture = process.env.MAGIC_USER_URL ? {url: process.env.MAGIC_USER_URL} : await startServer();
  let browser;
  try {
    browser = await chromium.launch({headless: true, channel: process.env.PLAYWRIGHT_CHANNEL || 'chrome'});
    const context = await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
    const page = await context.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const entry = new URL('/user?sign_id=magic-island-west', fixture.url).href;
    const api = endpoint => new URL(endpoint, fixture.url).href;
    const json = async endpoint => {
      const response = await page.request.get(api(endpoint));
      assert.equal(response.ok(), true, await response.text());
      return response.json();
    };
    async function capture(name) {
      const folder = process.env.MAGIC_TEST_ARTIFACTS;
      if (!folder) return;
      await fs.mkdir(folder, {recursive: true});
      await page.screenshot({path: path.join(folder, name + '.png')});
    }
    async function select(...ids) {
      for (const id of ids) await page.locator(`button[data-facility="${id}"]`).tap();
      assert.equal(await page.locator('#selected-rides').textContent(), `${ids.length}개 선택`);
      await page.locator('#plan-route').tap();
      await page.locator('#preview').waitFor();
    }
    async function pick(id) {
      await page.locator('#choose-reward').tap();
      await page.locator('#rewards').waitFor();
      assert.equal(await page.locator('#start-route').isDisabled(), true);
      await page.locator(`button[data-reward="${id}"]`).tap();
      const response = page.waitForResponse(answer => answer.url() === api('/api/user/itinerary/start'));
      await page.locator('#start-route').tap();
      const result = await response;
      assert.equal(result.ok(), true, await result.text());
      return result.json();
    }

    const reconnectPage = await context.newPage();
    const sessionEndpoint = api('/api/user/session');
    await reconnectPage.route(sessionEndpoint, route => route.abort('internetdisconnected'));
    await reconnectPage.goto(entry);
    await reconnectPage.locator('#connection').waitFor();
    assert.equal(await reconnectPage.locator('#connection-title').textContent(), '접속이 잠시 끊겼어요');
    assert.equal(await reconnectPage.locator('#connection-status').textContent(), '인터넷 연결을 확인한 뒤 다시 시도해 주세요.');
    await reconnectPage.unroute(sessionEndpoint);
    await reconnectPage.locator('#retry').tap();
    await reconnectPage.locator('#select').waitFor();
    await reconnectPage.close();

    await page.goto(entry);
    try {
      await page.locator('#select').waitFor();
    } catch (error) {
      console.error('QR 초기 연결:', await page.locator('#connection-status').textContent(), errors);
      throw error;
    }
    const starColors = await page.evaluate(() => ({
      splash: getComputedStyle(document.querySelector('.ticket-stars')).color,
      intro: getComputedStyle(document.querySelector('#select .journey-intro'), '::after').backgroundColor,
    }));
    assert.equal(starColors.intro, starColors.splash);
    for (const viewport of [{width: 320, height: 520}, {width: 320, height: 568}, {width: 667, height: 375}, {width: 390, height: 844}]) {
      await page.setViewportSize(viewport);
      await fit(page, 'select', '#plan-route');
    }
    assert.equal(await page.locator('.ride-choice').count(), 6);
    assert.equal(await page.locator('#plan-route').isDisabled(), true);
    await page.locator('[data-facility="gyro-drop"]').tap();
    await page.locator('[data-facility="gyro-drop"]').tap();
    assert.equal(await page.locator('#plan-route').isDisabled(), true);
    await capture('mobile-select');

    await select('comet-express', 'atlantis', 'gyro-spin');
    assert.equal(await page.locator('#preview-stops li').count(), 3);
    for (const viewport of [{width: 320, height: 520}, {width: 667, height: 375}, {width: 390, height: 844}]) {
      await page.setViewportSize(viewport);
      await fit(page, 'preview', '#choose-reward');
    }
    const firstOffer = (await json('/api/user/itinerary')).itinerary;
    await page.locator('#preview-stops').scrollIntoViewIfNeeded();
    const handles = page.locator('#preview-stops .route-drag-handle');
    const firstHandle = await handles.first().boundingBox();
    const lastHandle = await handles.last().boundingBox();
    assert.ok(lastHandle.width >= 44 && lastHandle.height >= 44);
    const touch = await context.newCDPSession(page);
    const reorder = page.waitForResponse(answer => answer.url() === api('/api/user/itinerary/reorder'));
    const from = {x: lastHandle.x + lastHandle.width / 2, y: lastHandle.y + lastHandle.height / 2, id: 1};
    await touch.send('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [from]});
    await touch.send('Input.dispatchTouchEvent', {type: 'touchMove',
      touchPoints: [{...from, y: firstHandle.y + 4}]});
    const estimates = page.locator('#route-totals dd, #preview-stops li p');
    assert.ok(await estimates.evaluateAll(nodes => nodes.every(node => getComputedStyle(node).visibility === 'visible')));
    assert.equal((await json('/api/user/itinerary')).itinerary.id, firstOffer.id);
    await touch.send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
    await touch.detach();
    const response = await reorder;
    assert.equal(response.ok(), true, await response.text());
    const nextOffer = (await response.json()).itinerary;
    assert.notEqual(nextOffer.id, firstOffer.id);
    assert.deepEqual(nextOffer.stops.map(stop => stop.facility_id),
                     [firstOffer.stops[2], ...firstOffer.stops.slice(0, 2)].map(stop => stop.facility_id));
    assert.deepEqual(new Set(nextOffer.stops.map(stop => stop.facility_id)), new Set(['comet-express', 'atlantis', 'gyro-spin']));
    await capture('mobile-preview');

    await page.locator('#preview-stops[aria-busy="true"]').waitFor({state: 'hidden'});
    await page.locator('#choose-reward').tap();
    await page.locator('#rewards').waitFor();
    const rewardActions = page.locator('#rewards .stage-actions button');
    assert.equal(await rewardActions.count(), 2);
    for (const viewport of [{width: 320, height: 520}, {width: 667, height: 375}, {width: 390, height: 844}]) {
      await page.setViewportSize(viewport);
      const shortPortrait = viewport.width === 320;
      const layout = await fit(page, 'rewards', '#start-route', {allowVerticalScroll: shortPortrait});
      const back = await rewardActions.first().boundingBox();
      const start = await rewardActions.last().boundingBox();
      assert.ok(back.y === start.y && back.height === start.height && start.width > back.width);
      if (shortPortrait) {
        assert.ok(layout.verticalScroll > 0);
        assert.ok(await page.evaluate(() => {
          window.scrollTo(0, document.documentElement.scrollHeight);
          const last = document.querySelector('#reward-choices').lastElementChild.getBoundingClientRect();
          const actions = document.querySelector('#rewards .stage-actions').getBoundingClientRect();
          return last.bottom <= actions.top + 1;
        }));
        await page.evaluate(() => window.scrollTo(0, 0));
      }
    }
    const images = page.locator('#reward-choices img');
    assert.equal(await images.count(), 10);
    for (const image of await images.all()) {
      await image.scrollIntoViewIfNeeded();
      assert.equal(await image.evaluate(async node => { await node.decode(); return node.naturalWidth; }), 512);
    }
    await page.evaluate(() => window.scrollTo(0, 0));
    await page.locator('button[data-reward="bag"]').tap();
    await capture('mobile-rewards');
    await page.locator('#back-to-preview').tap();
    await page.locator('#choose-reward').tap();
    assert.equal(await page.locator('button[data-reward="bag"]').getAttribute('aria-pressed'), 'true');

    await page.locator('#start-route').tap();
    await page.locator('#active').waitFor();
    assert.match(await page.locator('#remaining-walk').textContent(), /시설 입구까지 약 .*시뮬레이션 시간/);
    for (const width of [320, 390]) {
      await page.setViewportSize({width, height: 844});
      const layout = await page.locator('#active-stops [aria-current="step"]').evaluate(row => {
        const name = row.querySelector('strong').getBoundingClientRect();
        const badge = row.querySelector('.current-stop').getBoundingClientRect();
        return {gap: badge.left - name.right, sameLine: badge.top < name.bottom && badge.bottom > name.top,
          height: row.getBoundingClientRect().height};
      });
      assert.ok(layout.sameLine && layout.gap >= 8 && layout.height <= 54, JSON.stringify(layout));
    }
    await page.locator('#user-scene[data-rendered="true"]').waitFor({timeout: 25000});
    await fit(page, 'active', '#active .cancel-route');
    const active = await json('/api/user/itinerary');
    assert.equal(active.itinerary.reward_status, 'pending');
    assert.equal(active.itinerary.reward_id, 'bag');
    const overview = await json('/api/state');
    assert.equal(overview.comparison.percent, 100);
    assert.equal(overview.run_id, active.context.run_id);
    assert.ok(overview.qr.characters.some(character => character.character_id === active.character.character_id));
    await capture('mobile-active');

    await Promise.all([
      page.waitForNavigation({waitUntil: 'domcontentloaded'}),
      page.getByRole('button', {name: 'Magic Pass 새로고침'}).tap(),
    ]);
    await page.locator('#active').waitFor();
    assert.equal((await json('/api/user/itinerary')).itinerary.id, active.itinerary.id);
    await page.locator('#active .cancel-route').tap();
    assert.match(await page.locator('#cancel-help').textContent(), /이번 코스의 굿즈는 받을 수 없어요/);
    await capture('mobile-cancel');
    await page.locator('#keep-route').tap();
    await page.locator('#active .cancel-route').tap();
    await page.locator('#confirm-cancel').tap();
    await page.locator('#select').waitFor();
    assert.equal(await page.locator('#journey-message').isHidden(), true);
    assert.equal(await page.locator('#journey-message').textContent(), '');
    assert.equal((await json('/api/user/itinerary')).itinerary, null);
    assert.equal(await page.locator('#selected-rides').textContent(), '0개 선택');

    await page.setViewportSize({width: 360, height: 640});
    await select('atlantis', 'comet-express', 'gyro-spin', 'gyro-drop', 'gyro-swing', 'arcana-ride');
    await pick('bag');
    const userScene = page.locator('#user-scene[data-rendered="true"]');
    await userScene.waitFor();
    const mapDimensions = () => userScene.evaluate(async scene => {
      await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
      const canvas = scene.querySelector('canvas');
      return {width: canvas.width, height: canvas.height, zoom: scene.dataset.cameraZoom};
    });
    const mapBeforeScroll = await mapDimensions();
    const viewport = await context.newCDPSession(page);
    try {
      await viewport.send('Emulation.setSmallViewportHeightDifferenceOverride', {difference: 60});
      await page.setViewportSize({width: 360, height: 700});
      await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight));
      assert.ok(await page.evaluate(() => window.scrollY > 0));
      assert.deepEqual(await mapDimensions(), mapBeforeScroll);
    } finally {
      await viewport.send('Emulation.setSmallViewportHeightDifferenceOverride', {difference: 0});
      await viewport.detach();
    }
    await page.locator('#active .cancel-route').tap();
    await page.locator('#confirm-cancel').tap();
    await page.locator('#select').waitFor();
    await page.setViewportSize({width: 390, height: 844});

    await select('gyro-drop', 'arcana-ride');
    const started = await pick('bank');
    assert.equal(started.itinerary.reward_status, 'pending');
    const desktop = await browser.newContext({
      viewport: {width: 1280, height: 800},
      extraHTTPHeaders: {'X-Forwarded-For': '192.0.2.1'},
    });
    const main = await desktop.newPage();
    await main.goto(fixture.url);
    await main.waitForFunction(id => {
      const scene = window.inspectMagicMap?.();
      return scene?.comparisonPercent === 100 && scene.heatmapScale > 0 && scene.characters[id];
    }, started.character.character_id);
    assert.equal(await main.getByRole('heading', {name: '보상형 추천', exact: true}).isVisible(), true);
    const compare = main.getByRole('button', {name: '도입 효과 비교', exact: true});
    const [baseline] = await Promise.all([desktop.waitForEvent('page'), compare.click()]);
    await baseline.waitForFunction(() => window.inspectMagicMap?.().comparisonPercent === 0);
    assert.equal(await baseline.getByRole('heading', {name: '추천 미제공', exact: true}).isVisible(), true);
    assert.equal(new URL(baseline.url()).searchParams.get('adoption'), '0');
    assert.equal(await baseline.getByRole('button', {name: '세션 종료', exact: true}).count(), 0);
    assert.equal(await page.getByRole('button', {name: '세션 종료', exact: true}).count(), 0);
    for (const screen of [main, baseline]) {
      const legend = screen.getByRole('group', {name: '방문객 상태 범례'});
      assert.equal(await legend.getByText('입장 중').isVisible(), true);
      assert.equal(await legend.getByText('퇴장 중').isVisible(), true);
      assert.deepEqual(await legend.locator('.entering, .leaving').evaluateAll(
        swatches => swatches.map(swatch => getComputedStyle(swatch).backgroundColor)),
      ['rgb(12, 129, 118)', 'rgb(130, 77, 196)']);
    }
    assert.deepEqual(await baseline.evaluate(() => window.inspectMagicMap().characters), {});
    assert.equal(await baseline.evaluate(() => window.inspectMagicMap().heatmapScale), overview.comparison.density_scale);
    await compare.click();
    assert.equal(desktop.pages().length, 2);
    await baseline.close();

    const [dashboardState] = await Promise.all([
      main.waitForResponse(response => response.url() === api('/api/state')),
      main.getByRole('tab', {name: '운영자 대시보드'}).click(),
    ]);
    await main.waitForFunction(() => /명$/.test(document.getElementById('operator-present').textContent));
    const dashboard = await dashboardState.json();
    const afterComparison = await json('/api/user/itinerary');
    assert.equal(dashboard.run_id, overview.run_id);
    assert.equal(dashboard.comparison.percent, 100);
    assert.equal(afterComparison.context.run_id, overview.run_id);
    assert.equal(afterComparison.itinerary.id, started.itinerary.id);
    assert.ok(['active', 'completed'].includes(afterComparison.itinerary.phase));
    await main.locator('#crowd-results').waitFor({timeout: 60000});

    const other = await browser.newContext();
    const otherEntry = await other.request.post(api('/api/user/session'), {
      data: {contract_version: 'recommendation.v1', sign_id: 'magic-island-west'},
    });
    assert.equal(otherEntry.ok(), true, await otherEntry.text());
    const {character: target} = await otherEntry.json();
    await main.getByRole('tab', {name: '시뮬레이션', exact: true}).click();
    const picker = main.getByLabel('QR 캐릭터 찾기');
    await picker.selectOption(target.character_id);
    const detail = main.getByRole('complementary', {name: `QR 캐릭터 · ${target.character_id.slice(-6)}`});
    const endSession = detail.getByRole('button', {name: '세션 종료', exact: true});
    main.once('dialog', dialog => dialog.dismiss());
    await endSession.click();
    assert.equal(await detail.isVisible(), true);
    main.once('dialog', dialog => dialog.accept());
    const [endResponse] = await Promise.all([
      main.waitForResponse(response => response.url() === api('/api/operator/qr/session/end')),
      endSession.click(),
    ]);
    assert.equal(endResponse.ok(), true);
    await detail.waitFor({state: 'hidden'});
    assert.equal((await other.request.get(api('/api/user/session'))).status(), 401);
    assert.equal((await json('/api/user/itinerary')).itinerary.id, started.itinerary.id);
    await other.close();
    await desktop.close();

    await page.locator('#completed').waitFor({timeout: 240000});
    await fit(page, 'completed', '#continue-visit');
    const completed = await json('/api/user/itinerary');
    assert.equal(completed.itinerary.reward_status, 'earned');
    const earnedCards = page.locator('#earned-rewards > li');
    assert.equal(await earnedCards.count(), 1);
    await capture('mobile-earned');
    await page.locator('#continue-visit').tap();
    await page.locator('#select').waitFor();
    const continued = await json('/api/user/itinerary');
    assert.equal(continued.character.character_id, completed.character.character_id);
    assert.deepEqual(continued.character.position, completed.character.position);
    assert.deepEqual(continued.earned_rewards, [{route_id: completed.itinerary.id, reward_id: 'bank'}]);
    assert.match((await page.request.get(api('/api/user/itinerary'))).headers()['set-cookie'], /Max-Age=21600/);
    await select('gyro-swing');
    assert.equal(await page.locator('#preview-stops .route-drag-handle').count(), 0);
    await pick('cap');
    await page.locator('#completed').waitFor({timeout: 240000});
    const secondCompletion = await json('/api/user/itinerary');
    assert.equal(await earnedCards.count(), 2);
    assert.equal(await earnedCards.locator('.barcode-trigger').count(), 0);
    await page.locator('#continue-visit').tap();
    await page.locator('#select').waitFor();
    await select('comet-express');
    await pick('cap');
    await page.locator('#completed').waitFor({timeout: 240000});
    assert.equal(await earnedCards.count(), 3);
    await page.locator('#end-visit').tap();
    await page.locator('#restart-route').waitFor();
    const ended = await json('/api/user/itinerary');
    assert.equal(ended.itinerary.phase, 'finished');
    assert.equal(ended.itinerary.reward_status, 'earned');
    assert.deepEqual(ended.earned_rewards, [
      {route_id: completed.itinerary.id, reward_id: 'bank'},
      {route_id: secondCompletion.itinerary.id, reward_id: 'cap'},
      {route_id: ended.itinerary.id, reward_id: 'cap'},
    ]);
    await page.setViewportSize({width: 320, height: 568});
    assert.equal(await page.locator('#completed-message').textContent(), '기념품 숍에서 바코드를 사용해보세요.');
    const firstCard = earnedCards.first();
    const barcode = firstCard.locator('.barcode-trigger');
    const barcodeImage = firstCard.locator('canvas');
    assert.equal(await barcode.getAttribute('aria-expanded'), 'false');
    assert.ok(await barcode.evaluate(button => {
      const bounds = button.getBoundingClientRect();
      const gift = button.previousElementSibling.getBoundingClientRect();
      return bounds.height >= 44 && bounds.width >= 44 && bounds.left >= gift.right && bounds.right <= innerWidth &&
        button.textContent.trim() === '' && getComputedStyle(button).backgroundColor === 'rgba(0, 0, 0, 0)';
    }));
    assert.equal(await barcodeImage.isHidden(), true);
    await barcode.tap();
    assert.equal(await barcode.getAttribute('aria-expanded'), 'true');
    const demoCode = routeId => `DEMO-${routeId.slice(-6).toUpperCase()}`;
    assert.equal(await firstCard.locator('.reward-barcode strong').textContent(), demoCode(completed.itinerary.id));
    assert.ok(await barcodeImage.evaluate(canvas => {
      const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, 1).data;
      let transitions = 0;
      for (let x = 1; x < canvas.width; x++) {
        if (pixels[4 * x] !== pixels[4 * (x - 1)]) transitions++;
      }
      return transitions > 100 && document.documentElement.scrollWidth === innerWidth;
    }));
    await barcode.tap();
    assert.equal(await barcodeImage.isHidden(), true);
    await page.reload();
    await page.locator('#completed').waitFor();
    assert.equal(await earnedCards.count(), 3);
    for (const [index, reward] of ended.earned_rewards.entries()) {
      const card = earnedCards.nth(index);
      const trigger = card.locator('.barcode-trigger');
      await trigger.tap();
      assert.equal(await card.locator('.reward-barcode strong').textContent(), demoCode(reward.route_id));
      assert.equal(await card.locator('canvas').isVisible(), true);
      await trigger.tap();
    }
    await page.locator('#restart-route').tap();
    await page.locator('#select').waitFor();

    const comparison = await json('/api/operator/crowd?refresh=1');
    const {experiment, qr_rewards: qr} = comparison;
    assert.equal(qr.selected.bag >= 1, true);
    assert.equal(qr.cancelled.bag >= 1, true);
    assert.equal(qr.earned.bank >= 1, true);
    assert.equal(qr.earned.cap, 2);
    assert.equal(experiment.with_reward.visits, experiment.without_reward.visits);
    assert.equal(experiment.without_reward.participants, 0);
    assert.deepEqual(experiment.scenarios.map(row => row.guest_count), [120, 240, 480, 720, 1000, 1500]);
    assert.equal(experiment.spatial_cell_m, 20);
    assert.equal(experiment.spatial_sample_seconds, 15);
    for (const scenario of experiment.scenarios) {
      assert.equal(scenario.without_reward.participants, 0);
      assert.equal(scenario.without_reward.visits, scenario.with_reward.visits);
      const {mean, min, max} = scenario.gain_summary.wait_saved_per_guest_minutes;
      assert.ok(min <= mean && mean <= max);
      for (const {effective_cells, hotspot_percent} of Object.values(scenario.spatial_average)) {
        assert.ok(effective_cells >= 1 && effective_cells <= scenario.guest_count);
        assert.ok(hotspot_percent > 0 && hotspot_percent <= 100);
      }
      for (const key of ['effective_cells_increase', 'hotspot_reduction_pp']) {
        const {mean, min, max} = scenario.gain_summary[key];
        assert.ok(min <= mean && mean <= max);
      }
    }
    assert.equal(Object.values(experiment.with_reward.reward_choices).reduce((sum, value) => sum + value, 0),
      experiment.with_reward.participants);
    assert.deepEqual(errors, []);
    console.log('모바일 320×568·390×844·667×375: 선택, 코스, 굿즈 10종, 3D, 재접속, 취소와 완주 확인');
    console.log('코스 순서 변경, 남은 도보 시간, 마지막 하차 위치에서 계속 이용 및 종료 확인');
    console.log('100% 기본 지도·대시보드·QR의 실행 일치, 0% 창 단독 개방과 종료 후 코스 유지 확인');
    console.log('운영자 API: 지도 기준 수락 0명·규모별 이득 및 공간 분산·굿즈와 QR 집계 확인');
  } finally {
    try { if (browser) await browser.close(); } finally { await fixture.close?.(); }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
