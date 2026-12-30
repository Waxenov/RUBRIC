const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const html = fs.readFileSync(path.join(__dirname, '../docs/index.html'), 'utf8');
const parts = [...html.matchAll(/<script([^>]*)>([\s\S]+?)<\/script>/g)];
const seed = JSON.parse(parts.find(p => p[1].includes('snapshot'))[2]);
const model = parts.find(p => p[1].includes('board-model'))[2];
const ui = parts.find(p => p[1] === '')[2];
const ctx = {};
vm.runInNewContext(model,ctx);
const subjects = ctx.parseBoard(seed.body);
test('Девять дисциплин и отдельный расчёт', () => {
  assert.equal(subjects.length,9);
  const stats=ctx.totals(subjects);
  assert.equal(stats.files,6);
  assert.equal(stats.extra,1);
  assert.equal(stats.sent,0);
  assert.equal(stats.uploads,6);
  assert.equal(ctx.select(subjects,"pending","").length,6);
  assert.equal(ctx.select(subjects,"closed","").length,3);
  assert.equal(ctx.select(subjects,"all","расчет гпс")[0].code,"ПД");
  assert.equal(ctx.select(subjects,"all","минжасаров")[0].code,"ЭАвУО");
});
test('Отметка основной работы не закрывает ГПС', () => {
  const update=seed.body.replace("[ ] Загружено в ОмГТУ · «Контур»","[X] Загружено в ОмГТУ · «Контур»");
  const parsed=ctx.parseBoard(update.replaceAll("\n","\r\n"));
  assert.equal(ctx.totals(parsed).sent,1);
  assert.equal(ctx.totals(parsed).extraSent,0);
  assert.ok(ctx.select(parsed,"pending","ГПС").length);
  assert.equal(ctx.select(ctx.parseBoard(update.replace("[ ] Загружен отдельный","[x] Загружен отдельный")),"pending","ГПС").length,0);
});
test('Новая задача, заметка и пустой ответ', () => {
  const parsed=ctx.parseBoard(seed.body+"\n\n## К · Курс\n- [ ] Сверить сроки\n\nНовая заметка");
  assert.equal(parsed.length,10);
  assert.equal(ctx.select(parsed,"open","новая заметка")[0].tasks[0].kind,"todo");
  assert.throws(()=>ctx.parseBoard("пусто"));
});
test('Загрузка GitHub, обновление и последняя копия при сбое', async () => {
  const elements={},cache=new Map();
  function getElementById(id) {
    return elements[id]??={textContent: id==="snapshot"? JSON.stringify(seed):"", value:"", setAttribute(){},addEventListener(){}};
  }
  let live={number:1,...seed,body:seed.body.replace("[ ] Загружено","[x] Загружено")+"\n<img src=x onerror=alert()>"};
  const page={document:{getElementById,querySelectorAll:()=>[],addEventListener(){}},
    window:{addEventListener(){}}, localStorage:{getItem:k=>cache.get(k),setItem:(k,v)=>cache.set(k,v)},
    AbortController, setTimeout,clearTimeout,setInterval(){},
    fetch:async(url,options)=>{
      assert.equal(url,"https://api.github.com/repos/Waxenov/RUBRIC/issues/1");
      assert.equal(options.credentials,"omit");
      if (!live) throw Error('offline');
      return {ok:true,json:async()=>live};
    }};
  vm.runInNewContext(model+"\n"+ui,page);
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(elements.sent.textContent,"1/6");
  assert.equal(elements.sync.className,"sync ok");
  assert.match(elements.list.innerHTML,/&lt;img/);
  assert.doesNotMatch(elements.list.innerHTML,/<img/);
  live={...live,body:seed.body+"\n- [ ] Проверить новый отчёт"};
  await page.refresh();
  assert.equal(elements.sent.textContent,"0/6");
  assert.match(elements.next.innerHTML,/Проверить новый отчёт/);
  live=null;
  await page.refresh();
  assert.equal(elements.sync.className,"sync warn");
  assert.match(elements.next.innerHTML,/Проверить новый отчёт/);
});
