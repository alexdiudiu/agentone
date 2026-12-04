// v49 knowledge v2 acceptance: API uploads, ingestion, retrieval debug, UI.
const {chromium} = require(process.env.PLAYWRIGHT_MODULE);
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');

const fixture = JSON.parse(fs.readFileSync(process.env.AGENTONE_PREVIEW_FIXTURE, 'utf8'));
const base = process.env.AGENTONE_PREVIEW_BASE || 'http://127.0.0.1:32191';
const out = process.env.AGENTONE_EVIDENCE_DIR || 'evidence/v49';
fs.mkdirSync(out, {recursive: true});

async function api(uri, method = 'GET', body) {
  const response = await fetch(base + uri, {
    method,
    headers: {'Content-Type': 'application/json',
      Authorization: 'Bearer ' + fixture.owner_token},
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : {};
  if (!response.ok) throw new Error(`${method} ${uri} -> ${response.status} ${text}`);
  return data;
}

const b64 = buffer => buffer.toString('base64');
const files = {
  'guide.md': {mime: 'text/markdown', buffer: fs.readFileSync('/tmp/kb_fixtures/guide.md')},
  'spec.docx': {mime: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    buffer: fs.readFileSync('/tmp/kb_fixtures/spec.docx')},
  'page.html': {mime: 'text/html', buffer: fs.readFileSync('/tmp/kb_fixtures/page.html')},
  'brief.pdf': {mime: 'application/pdf', buffer: fs.readFileSync('/tmp/kb_fixtures/brief.pdf')},
};

(async () => {
  const name = 'v49 验收 ' + Date.now().toString(36).slice(-5);
  const kb = await api('/api/knowledge/bases', 'POST',
    {name, chunk_size: 600, chunk_overlap: 80});
  for (const [file, meta] of Object.entries(files)) {
    if (file === 'guide.md') continue; // uploaded through the console below
    await api(`/api/knowledge/bases/${kb.id}/documents`, 'POST',
      {name: file, mime: meta.mime, content_b64: b64(meta.buffer)});
  }

  const browser = await chromium.launch({
    executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE,
    args: ['--disable-features=LocalNetworkAccessChecks,PrivateNetworkAccessChecks,BlockInsecurePrivateNetworkRequests'],
  });
  const errors = [];
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1000}, acceptDownloads: true});
    page.setDefaultTimeout(60000);
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(base + '/');
    await page.fill('#login-token', fixture.owner_token);
    await page.click('#login-form button');
    await page.waitForSelector('#app:not(.hidden)');
    await page.goto(base + '/#/knowledge');
    await page.waitForSelector('text=' + name);
    await page.screenshot({path: path.join(out, 'knowledge-list.png'), fullPage: true});
    await page.locator('[data-kb-open]').first().click();
    await page.waitForSelector('#kn-file');
    await page.locator('#kn-file').setInputFiles({
      name: 'guide.md', mimeType: 'text/markdown', buffer: files['guide.md'].buffer});
    await page.click('#kn-upload');
    await page.locator('#toast-root .toast').waitFor();
    const uploadToast = await page.locator('#toast-root .toast').innerText();
    assert.match(uploadToast, /已上传/);
    await page.waitForTimeout(1500);

    // Wait for asynchronous parsing/ingestion of all four documents.
    const deadline = Date.now() + 180000;
    let docs = [];
    while (Date.now() < deadline) {
      docs = (await api(`/api/knowledge?base_id=${kb.id}`)).items || [];
      const states = [];
      for (const doc of docs) {
        const detail = await api(`/api/knowledge/${doc.id}`);
        states.push(detail.versions[0]?.ingestion_state);
      }
      if (docs.length === 4 && states.every(s => s === 'READY')) break;
      if (states.some(s => s === 'FAILED')) {
        throw new Error('ingestion failed: ' + JSON.stringify(states));
      }
      await page.waitForTimeout(3000);
    }
    assert.equal(docs.length, 4);
    const pdfDoc = docs.find(d => d.original_name === 'brief.pdf');
    assert.ok(pdfDoc, 'pdf document missing');
    assert.ok(pdfDoc.chunk_count > 0);
    const chunks = await api(`/api/knowledge/${pdfDoc.id}/chunks`);
    assert.ok((chunks.items || []).length > 0);
    const hits = (await api('/api/knowledge/search', 'POST',
      {query: '酒店上限', base_ids: [kb.id], limit: 5})).items || [];
    assert.ok(hits.some(hit => hit.excerpt.includes('500') || hit.excerpt.includes('酒店')));
    const pdfHits = (await api('/api/knowledge/search', 'POST',
      {query: 'PDF test', base_ids: [kb.id], limit: 5})).items || [];
    assert.ok(pdfHits.length > 0, 'pdf text not retrievable');

    await page.reload();
    await page.waitForSelector('#kn-file');
    await page.locator('text=酒店').first().waitFor({state: 'visible'}).catch(() => {});
    await page.locator('[data-kn-chunks]').first().click();
    await page.waitForSelector('text=分块预览');
    await page.screenshot({path: path.join(out, 'knowledge-chunks.png'), fullPage: true});
    await page.evaluate(() => { document.querySelector('#modal-root').innerHTML = ''; });
    await page.fill('#kn-query', '酒店上限');
    await page.click('#kn-search');
    await page.locator('#kn-results').locator('text=500').first().waitFor({state: 'visible'});
    await page.screenshot({path: path.join(out, 'knowledge-search.png'), fullPage: true});
    assert.deepEqual(errors, []);

    // Agent capability binding shows the base-qualified version label.
    await page.goto(base + '/#/agents/' + fixture.agent + '?tab=capabilities');
    await page.waitForSelector('#kn-ids');
    const labels = await page.locator('#kn-ids option').allInnerTexts();
    assert.ok(labels.some(label => label.includes(name.split(' ').pop()) || label.includes(name)),
      labels.join('|'));
    console.log(JSON.stringify({base: name, documents: docs.length,
      pdf_chunks: pdfDoc.chunk_count, hits: hits.length,
      label: labels.find(label => label.includes('v49')) || '', browser_errors: 0}));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error.message); process.exitCode = 1; });
