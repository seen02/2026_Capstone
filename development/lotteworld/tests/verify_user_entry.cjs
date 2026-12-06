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

async function fit(page, stage, action) {
  const result = await page.evaluate(({stage, action}) => {
    const button = document.querySelector(action);
    const rect = button.getBoundingClientRect();
    return {
      stageVisible: !document.getElementById(stage).hidden,
      horizontalScroll: document.documentElement.scrollWidth - innerWidth,
      buttonVisible: rect.top >= 0 && rect.bottom <= innerHeight + 1,
      targetHeight: rect.height,
    };
  }, {stage, action});
  assert.equal(result.stageVisible, true);
  assert.ok(result.horizontalScroll <= 1, `가로 넘침 ${result.horizontalScroll}px`);
  assert.equal(result.buttonVisible, true, `${stage} 첫 화면에서 주요 버튼이 가려짐`);
  assert.ok(result.targetHeight >= 44, `${stage} 터치 대상 높이가 44px 미만`);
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

    await page.goto(entry);
    await page.locator('#select').waitFor();
    for (const viewport of [{width: 320, height: 568}, {width: 667, height: 375}, {width: 390, height: 844}]) {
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
    assert.deepEqual(new Set((await json('/api/user/itinerary')).itinerary.stops.map(stop => stop.facility_id)),
      new Set(['comet-express', 'atlantis', 'gyro-spin']));
    await capture('mobile-preview');

    await page.locator('#choose-reward').tap();
    for (const viewport of [{width: 320, height: 568}, {width: 667, height: 375}, {width: 390, height: 844}]) {
      await page.setViewportSize(viewport);
      await fit(page, 'rewards', '#start-route');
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
    await page.locator('#user-scene[data-rendered="true"]').waitFor({timeout: 25000});
    const active = await json('/api/user/itinerary');
    assert.equal(active.itinerary.reward_status, 'pending');
    assert.equal(active.itinerary.reward_id, 'bag');
    const overview = await json('/api/state');
    assert.ok(overview.qr.characters.some(character => character.character_id === active.character.character_id));
    await capture('mobile-active');

    await page.reload();
    await page.locator('#active').waitFor();
    assert.equal((await json('/api/user/itinerary')).itinerary.id, active.itinerary.id);
    await page.locator('#active .cancel-route').tap();
    assert.match(await page.locator('#cancel-help').textContent(), /보상을 받을 수 없어요/);
    await capture('mobile-cancel');
    await page.locator('#keep-route').tap();
    await page.locator('#active .cancel-route').tap();
    await page.locator('#confirm-cancel').tap();
    await page.locator('#select').waitFor();
    assert.match(await page.locator('#journey-message').textContent(), /취소됐어요/);
    assert.equal((await json('/api/user/itinerary')).itinerary, null);
    assert.equal(await page.locator('#selected-rides').textContent(), '0개 선택');

    await select('gyro-drop', 'arcana-ride');
    const started = await pick('bank');
    assert.equal(started.itinerary.reward_status, 'pending');
    await page.locator('#completed').waitFor({timeout: 240000});
    assert.equal((await json('/api/user/itinerary')).itinerary.reward_status, 'earned');
    await capture('mobile-earned');
    await page.locator('#restart-route').tap();
    await page.locator('#select').waitFor();

    const comparison = await json('/api/operator/crowd?refresh=1');
    const {experiment, qr_rewards: qr} = comparison;
    assert.equal(qr.selected.bag >= 1, true);
    assert.equal(qr.cancelled.bag >= 1, true);
    assert.equal(qr.earned.bank >= 1, true);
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
    console.log('운영자 API: 지도 기준 수락 0명·규모별 이득 및 공간 분산·굿즈와 QR 집계 확인');
  } finally {
    try { if (browser) await browser.close(); } finally { await fixture.close?.(); }
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
