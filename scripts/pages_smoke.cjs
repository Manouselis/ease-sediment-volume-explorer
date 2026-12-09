/* Run make_browser_fixtures.py and serve a built Pages directory first. */
'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const {chromium} = require('playwright');

const base = process.env.EASE_PAGES_URL || 'http://127.0.0.1:8790/ease-sediment-volume-explorer/';
const qa = path.join(__dirname, '..', 'qa', 'pages');
const fixtures = path.join(qa, 'fixtures');
const view = (page, name) => page.locator('[data-view="' + name + '"]');
const screenshot = (page, name) => page.screenshot({path:path.join(qa, name)});
const close = (a, b) => assert.ok(Math.abs(a - b) < 1e-6, `${a} differs from ${b}`);

async function open(page, id) {
  const panel = page.locator('#' + id);
  if (!await panel.evaluate(details => details.open)) await panel.locator(':scope > summary').click();
}
async function finished(page, selector) {
  await page.waitForFunction(target => {
    const result = document.querySelector(target);
    return !result.hidden || document.querySelector('.form-error:not([hidden])');
  }, selector, {timeout:120000});
  const error = page.locator('.form-error:not([hidden])');
  assert.deepEqual(await error.allTextContents(), []);
}
async function save(page, selector) {
  const pending = page.waitForEvent('download');
  await page.locator(selector).click();
  return await pending;
}
async function summary(page) {
  const file = await save(page, '#export-summary');
  return JSON.parse(fs.readFileSync(await file.path(), 'utf8'));
}

(async () => {
  fs.mkdirSync(qa, {recursive:true});
  const browser = await chromium.launch({
    executablePath: process.env.CHROME_EXECUTABLE || '/usr/bin/google-chrome',
    args:['--no-sandbox','--enable-unsafe-swiftshader','--no-proxy-server']
  });
  const context = await browser.newContext({viewport:{width:1440,height:1000}, acceptDownloads:true});
  const page = await context.newPage();
  const errors = [];
  const sends = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => {
    if (message.type() === 'error' && message.text().startsWith('EASE browser worker')) {
      console.error(message.text());
    }
  });
  page.on('request', request => {if (request.method() !== 'GET') sends.push(request.url());});
  try {
    await page.goto(base);
    await page.keyboard.press('Tab');
    assert.match(await page.locator(':focus').textContent(), /Skip to content/i);
    await page.locator('[data-stat="above"]').getByText('2,616.7 m³', {exact:true}).waitFor();
    assert.ok(await page.locator('.hero-figure img').evaluate(img => img.complete && img.naturalWidth));
    assert.equal(new URL(await page.getByRole('link', {name:'Bathymetry source'}).getAttribute('href')).hostname, 'maps.rijkswaterstaat.nl');
    await page.getByRole('link', {name:'Build information'}).click();
    await page.getByRole('heading', {name:'Build information',exact:true}).waitFor();
    assert.match(await page.locator('main code').textContent(), /^[a-f0-9]{40}$/);
    await page.goBack();
    await page.getByRole('link', {name:'Try the public example'}).click();
    await page.waitForFunction(() => document.querySelector('#chart')?.data?.[0]?.type === 'surface');
    assert.equal(await page.locator('#metric-above').textContent(),'2,616.7');
    assert.equal((await save(page, '#export-bundle')).suggestedFilename(),'bundle.zip');

    await page.goto(base);
    await screenshot(page,'desktop-home.png');
    await page.getByRole('link', {name:'Analyse your own survey'}).click();
    await page.locator('#survey-drop').waitFor();
    assert.equal(await page.locator('#survey-file').isEnabled(), true);
    assert.equal(await page.locator('input[type=password]').count(), 0);
    await screenshot(page,'direct-upload.png');

    assert.equal(await page.locator('#rosbag-controls').evaluate(details => details.open), true);
    await page.locator('#rosbag-folder').setInputFiles(path.join(fixtures,'rosbag'));
    await finished(page,'#rosbag-review');
    await open(page, 'recording-details');
    await page.waitForFunction(() => document.getElementById('rosbag-image').data?.[0]?.type === 'heatmap');
    assert.match(await page.locator('#rosbag-stats').textContent(), /Decoded sonar frames2/);
    assert.equal(await page.locator('#run-analysis').isDisabled(), true);
    await page.locator('#rosbag-frame').selectOption({index:1});
    const review = await save(page, '#rosbag-export');
    const report = JSON.parse(fs.readFileSync(await review.path(), 'utf8'));
    assert.deepEqual(report.parts.map(part => part.file), ['synthetic_0.db3','synthetic_1.db3']);
    assert.equal(report.volume_available, false);
    assert.equal(await page.locator('#cloud-controls').evaluate(details => details.open), true);
    assert.equal(await page.locator('#cloud-mode').inputValue(), 'survey');
    assert.equal(await page.locator('#cloud-scope').inputValue(), 'whole');
    assert.equal(await page.locator('#cloud-mode').isVisible(), false);
    assert.equal(await page.locator('#cloud-window').inputValue(), '6');
    await open(page, 'cloud-options');
    await page.locator('#cloud-mode').selectOption('index');
    await page.locator('#cloud-use-frame').click();
    await page.locator('#cloud-build').click();
    await finished(page,'#cloud-result');
    await page.waitForFunction(() => document.getElementById('cloud-plot').data?.[0]?.type === 'scatter3d');
    assert.match(await page.locator('#cloud-note').textContent(), /Choose a frame in metres/);
    assert.equal(await page.locator('#cloud-export').isVisible(), false);
    await page.locator('#cloud-mode').selectOption('survey');
    await page.locator('#cloud-time').fill('0');
    assert.equal(await page.locator('#cloud-experimental').isChecked(), true);
    assert.equal(await page.locator('#cloud-calibration-choice').inputValue(), 'ease_echo_6m');
    await page.locator('#cloud-build').click();
    await page.locator('#cloud-error').waitFor();
    assert.match(await page.locator('#cloud-error').textContent(), /404-row × 256-column/);
    await page.locator('#cloud-calibration-choice').selectOption('file');
    await page.locator('#cloud-calibration').setInputFiles(path.join(fixtures,'cloud-calibration.json'));
    await page.locator('#cloud-build').click();
    await finished(page,'#cloud-result');
    assert.match(await page.locator('#cloud-summary').textContent(), /1,488 points displayed · Accepted pings 2/);
    const cloud = await save(page, '#cloud-export');
    assert.equal(cloud.suggestedFilename(), 'synthetic-returns.zip');
    assert.equal(fs.readFileSync(await cloud.path()).subarray(0, 2).toString(), 'PK');
    await page.waitForFunction(() => document.getElementById('cloud-plot').data?.[1]?.x.length === 2);
    await page.waitForFunction(() => document.getElementById('rosbag-track').data?.[1]?.x.length === 2);
    assert.match(await page.locator('#cloud-window-summary').textContent(), /0 to 6 s into the recording/);

    const experimental = JSON.parse(fs.readFileSync(path.join(fixtures,'cloud-calibration.json'), 'utf8'));
    experimental.verified = false;
    experimental.pose.acquisition_latency_s = 0;
    experimental.pose.position_source = 'gnss_utc';
    await page.locator('#cloud-calibration').setInputFiles({
      name:'experimental.json', mimeType:'application/json', buffer:Buffer.from(JSON.stringify(experimental))
    });
    assert.equal(await page.locator('#cloud-result').isVisible(), false);
    await page.waitForFunction(() => document.getElementById('rosbag-track').data?.length === 1);
    await page.locator('#cloud-experimental').uncheck();
    await page.locator('#cloud-build').click();
    await page.locator('#cloud-error').waitFor();
    assert.match(await page.locator('#cloud-error').textContent(), /Allow experimental calibration/);
    await page.locator('#cloud-experimental').check();
    await page.locator('#cloud-build').click();
    await finished(page,'#cloud-result');
    assert.match(await page.locator('#cloud-note').textContent(), /Experimental acoustic reconstruction/);
    assert.equal((await save(page, '#cloud-export')).suggestedFilename(), 'synthetic-experimental-returns.zip');

    await page.locator('#rosbag-folder').setInputFiles(path.join(fixtures,'bed-rosbag'));
    await page.waitForFunction(() => document.getElementById('rosbag-stats').textContent.includes('Decoded sonar frames10'));
    assert.equal(await page.locator('#cloud-scope').inputValue(),'whole');
    assert.equal(await page.locator('#cloud-mode').isVisible(),false);
    await screenshot(page,'browser-rosbag-simple.png');
    await page.locator('#cloud-build').click();
    await finished(page,'#cloud-result');
    assert.match(await page.locator('#cloud-summary').textContent(), /2,560 points displayed · Accepted pings 10/);
    assert.match((await save(page,'#cloud-export')).suggestedFilename(), /whole-recording-ply/);
    await page.locator('#bed-pick').click();
    await finished(page,'#bed-result');
    await page.waitForFunction(() => document.getElementById('bed-overlay').data?.[1]?.x?.length > 0);
    await page.locator('#bed-result summary').filter({hasText:'Exclude or restore returns'}).click();
    await page.locator('#bed-toggle-beam').click();
    await page.locator('#bed-use').click();
    await page.locator('#reference-elevation').waitFor();
    assert.equal(await page.locator('#bed-use').isDisabled(), true);
    assert.equal(await page.locator('#surface-method').isVisible(), false);
    assert.equal(await page.locator('#cell-size').inputValue(), '0.2');
    await open(page, 'bed-downloads');
    const bed = await save(page, '#bed-export');
    assert.match(fs.readFileSync(await bed.path(),'utf8'), /^x,y,z,sonar_ping,sonar_beam/);
    assert.equal(await page.locator('#vertical-datum').inputValue(), 'ROS bag local up');
    assert.ok(await page.locator('#reference-mode option[value="profile"]').isDisabled());
    await page.locator('#reference-elevation').fill('-1');
    assert.equal(await page.locator('#reference-note').inputValue(), '');
    assert.equal(await page.locator('#reference-note').evaluate(input => input.required), false);
    await open(page, 'volume-controls');
    await page.locator('#cell-size').fill('.1');
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    const flat = (await summary(page)).summary;
    assert.equal(flat.source_kind,'reviewed_ros_bed');
    assert.equal(flat.reference_note, '');
    assert.equal(await page.locator('.reference-description').isVisible(), false);
    assert.ok(Math.abs(flat.positive_volume_m3 / flat.valid_area_m2 - .28) < .008);
    assert.match(fs.readFileSync(await (await save(page,'#export-fragments')).path(),'utf8'), /supported_area_m2/);
    const wholeRunBundle = await save(page, '#export-bundle');
    const wholeRunArchive = fs.readFileSync(await wholeRunBundle.path());
    assert.ok(wholeRunArchive.includes('observed-swath.geojson'));
    assert.ok(wholeRunArchive.includes('fragments.csv'));
    await view(page,'bed').click();
    await page.waitForFunction(() => document.getElementById('chart').data?.[0]?.type === 'mesh3d');
    const surface = await page.locator('#chart').evaluate(node => ({
      triangles: node.data[0].i.length, names:node.data.map(trace=>trace.name),
      reference:node.data[1].z.every(z=>z===-1)
    }));
    assert.ok(surface.triangles > 0 && surface.reference);
    assert.match(surface.names[1],/Flat reference \(-1 m\)/);
    assert.ok(Number(await page.locator('#vertical-scale-note').getAttribute('data-factor')) <= 5);
    await page.locator('#vertical-scale').selectOption('1');
    assert.equal((await summary(page)).summary.positive_volume_m3, flat.positive_volume_m3);
    await page.locator('#max-edge').fill('3.5');
    assert.equal(await page.locator('#bed-use').isDisabled(), true);
    assert.equal(await page.locator('#results').isVisible(), false);
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    assert.equal((await summary(page)).provenance.configuration.max_edge, 3.5);

    await page.getByText('Use a surveyed NAP height tie',{exact:true}).click();
    await page.locator('#bed-nap').fill('1.72');
    await page.locator('#bed-control').fill('Synthetic height tie and independently known flat bed');
    assert.equal(await page.locator('#results').isVisible(),false);
    await page.locator('#bed-use').click();
    await page.locator('#reference-mode').selectOption('profile');
    await page.locator('#profile-coverage').selectOption('area');
    await page.locator('#profile-water').fill('1.2');
    for (const [field, value] of Object.entries({x1:'128410.08',y1:'445806',x2:'128410.08',y2:'445809'})) {
      await page.locator('#profile-' + field).fill(value);
    }
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    const l8 = (await summary(page)).summary;
    assert.equal(l8.vertical_datum,'NAP');
    assert.ok(Math.abs(l8.positive_volume_m3 / l8.valid_area_m2 - 1) < .008);

    const rows = ['x,y,z'];
    for (let x=0;x<=4;x++) for (let y=0;y<=4;y++) rows.push(`${x},${y},${1+x/10+y/100}`);
    const dataTransfer = await page.evaluateHandle(csv => {
      const transfer = new DataTransfer();
      transfer.items.add(new File([csv], 'synthetic-survey.csv', {type:'text/csv'}));
      return transfer;
    }, rows.join('\n'));
    await page.locator('#survey-drop').dispatchEvent('drop',{dataTransfer});
    await dataTransfer.dispose();
    assert.equal(await page.locator('#survey-name').textContent(),'synthetic-survey.csv');
    assert.equal(await page.locator('#rosbag-review').isVisible(), false);
    await page.locator('#inspect-survey').click();
    await finished(page,'#survey-preview');

    await page.locator('#reference-mode').selectOption('constant');
    await page.locator('#reference-elevation').fill('0');
    await page.getByText('Describe this reference (optional)',{exact:true}).click();
    await page.locator('#reference-note').fill('Synthetic flat design');
    await page.locator('#surface-method').selectOption('kriging');
    await page.locator('#kriging-model').selectOption('gaussian');
    await page.locator('#kriging-fit').selectOption('manual');
    await page.locator('#kriging-range').fill('7');
    await page.locator('#kriging-fields details summary').click();
    await page.locator('#kriging-neighbors').fill('8');
    await page.locator('#kriging-radius').fill('10');
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    await view(page,'uncertainty').click();
    const run = await summary(page);
    assert.equal(run.provenance.configuration.kriging_range,7);
    assert.equal(run.provenance.configuration.kriging_neighbors,8);
    assert.equal(run.provenance.configuration.kriging_radius,10);
    close(run.summary.valid_area_m2,16);
    await screenshot(page,'browser-own-survey-kriging.png');
    await page.locator('[data-language=nl]').click();
    assert.match(await page.locator('#runtime-footer').textContent(), /Analyse in de browser/);
    await page.locator('[data-language=en]').click();

    await page.locator('#survey-file').setInputFiles(path.join(fixtures,'survey.zip'));
    await page.locator('#inspect-survey').click();
    await finished(page,'#survey-preview');
    assert.match(await page.locator('#survey-preview').textContent(), /25/);

    await page.locator('#reference-mode').selectOption('file');
    await page.locator('#reference-type').selectOption('previous');
    await page.locator('#reference-file').setInputFiles(path.join(fixtures,'survey.zip'));
    await page.locator('#reference-note').fill('Same synthetic PointZ survey');
    await page.locator('#surface-method').selectOption('tin');
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    const pointz = await summary(page);
    close(pointz.summary.valid_area_m2,16);
    close(pointz.summary.positive_volume_m3,0);
    close(pointz.summary.negative_volume_m3,0);

    await page.locator('#reference-type').selectOption('design');
    await page.locator('#survey-file').setInputFiles(path.join(fixtures,'compressed.tif'));
    await page.locator('#inspect-survey').click();
    await finished(page,'#survey-preview');
    assert.match(await page.locator('#survey-preview').textContent(), /24/);
    await page.locator('#reference-mode').selectOption('constant');
    await page.locator('#reference-elevation').fill('-3');
    await page.locator('#reference-note').fill('Synthetic raster comparison');
    await page.locator('#surface-method').selectOption('tin');
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    const geotiff = await save(page,'#export-geotiff');
    await geotiff.saveAs(path.join(qa,'browser-difference.tif'));

    await page.locator('#survey-file').setInputFiles(path.join(fixtures,'paired-survey.csv'));
    await open(page, 'survey-options');
    await page.locator('#survey-preprocess').check();
    await page.locator('#survey-sounding').setInputFiles(path.join(fixtures,'SNDG00001'));
    await page.locator('#inspect-survey').click();
    await finished(page,'#survey-preview');
    assert.match(await page.locator('#survey-preview').textContent(), /Soundings excluded for missing corrections1/);
    assert.match(await page.locator('#survey-preview').textContent(), /4/);

    await page.locator('#survey-file').setInputFiles(path.join(fixtures,'paired-rd-new.zip'));
    await page.locator('#survey-sounding').setInputFiles(path.join(fixtures,'SNDG00001'));
    await page.locator('#reference-mode').selectOption('profile');
    await page.locator('#profile-coverage').selectOption('track');
    await page.locator('#profile-alignment').selectOption('fitted');
    await page.locator('#profile-water').fill('-5.7');
    await page.locator('#crs').fill('EPSG:32631');
    await page.locator('#inspect-survey').click();
    await page.locator('#inspect-error').waitFor();
    assert.match(await page.locator('#inspect-error').textContent(), /coordinate systems do not match/);
    assert.equal(await page.locator('#form-error').isVisible(), false);
    await page.locator('#crs').fill('EPSG:28992');
    await page.locator('#inspect-survey').click();
    await finished(page,'#survey-preview');
    assert.match(await page.locator('#survey-preview').textContent(), /Soundings excluded for missing corrections1/);
    assert.equal(await page.locator('#track-processing-note').isVisible(), true);
    assert.equal(await page.locator('#surface-method').isVisible(), false);
    await page.locator('#run-analysis').click();
    await finished(page,'#profile-result');
    assert.match(await page.locator('#profile-result').textContent(), /Compared soundings4/);
    await page.locator('#profile-coverage').selectOption('area');
    assert.equal(await page.locator('#surface-method').isVisible(), true);
    await page.locator('#profile-coverage').selectOption('track');
    await page.locator('#survey-preprocess').uncheck();

    if (process.env.EASE_BROWSER_LARGE) {
      const file = process.env.EASE_BROWSER_LARGE;
      assert.equal(fs.statSync(file).size,104857600);
      await page.locator('#survey-file').setInputFiles(file);
      await page.locator('#inspect-survey').click();
      await finished(page,'#survey-preview');
      console.log('100 MiB file inspected in the browser');
    }

    await page.locator('#load-demo').click();
    await page.locator('#demo-source').waitFor();
    await finished(page,'#survey-preview');
    assert.match(await page.locator('#preview-stats').textContent(), /12,000/);
    assert.equal(await page.locator('#results').isVisible(), false);
    await page.locator('#inspect-survey').click();
    await page.waitForFunction(() => document.querySelector('#analysis-form').getAttribute('aria-busy') === 'false');
    assert.deepEqual(await page.locator('.form-error:not([hidden])').allTextContents(), []);
    assert.match(await page.locator('#preview-stats').textContent(), /12,000/);
    await page.locator('#surface-method').selectOption('tin');
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    const tin = await summary(page);
    close(tin.summary.positive_volume_m3,2616.6737851464727);
    close(tin.summary.negative_volume_m3,829.9073631364955);
    await page.locator('#surface-method').selectOption('kriging');
    await page.locator('#kriging-fit').selectOption('auto');
    // Restore defaults after tuning the manual example.
    await page.locator('#kriging-model').selectOption('spherical');
    if (!(await page.locator('#kriging-fields details').getAttribute('open') !== null)) {
      await page.locator('#kriging-fields details summary').click();
    }
    await page.locator('#kriging-neighbors').fill('16');
    await page.locator('#kriging-radius').fill('20');
    await page.locator('#run-analysis').click();
    await finished(page,'#results');
    const kriging = await summary(page);
    close(kriging.summary.positive_volume_m3,2598.930731656686);
    close(kriging.summary.negative_volume_m3,812.663903790143);

    const mobile = await browser.newPage({viewport:{width:390,height:844}, isMobile:true, hasTouch:true, deviceScaleFactor:1});
    await mobile.goto(base);
    await mobile.getByRole('link',{name:'Analyse your own survey'}).click();
    await mobile.getByText('Drop your survey here',{exact:true}).waitFor();
    assert.ok(await mobile.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
    await screenshot(mobile,'mobile-explorer.png');
    await mobile.close();
    assert.deepEqual(errors,[]);
    assert.deepEqual(sends,[], 'Browser runtimes must not POST survey data');
    console.log('Direct upload, whole ROS recording cloud and volume, browser TIN/Kriging, PointZ, GeoTIFF, SND, exports and mobile passed');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
