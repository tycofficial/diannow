// Exercise the actual viewer in memory. No peer, disk uploads or local desktop needed.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { setImmediate as flush } from 'node:timers/promises';
import { runInNewContext } from 'node:vm';

const source = readFileSync(new URL('../wifi/files.js', import.meta.url), 'utf8');
const folder = '2026-12-24 21-08-03 · 3 个文件';

function element(tag) {
  return {
    tag, children: [], textContent: '',
    append(...nodes) { this.children.push(...nodes); },
    setAttribute() {},
    querySelectorAll() { return []; },
    replaceChildren() { this.children = []; },
  };
}

function viewer() {
  const panel = element('div'), toolbar = element('div'), sent = [];
  const channel = {
    readyState: 'connecting', bufferedAmount: 0,
    send(data) {
      assert.equal(this.readyState, 'open');
      sent.push(typeof data === 'string' ? JSON.parse(data) : data);
    },
    close() { this.readyState = 'closed'; this.onclose(); },
  };
  const window = {
    diannowWindowTools: { modal: () => panel, decorate() {}, openDialog: () => true },
    diannowAccessoryPeer: () => ({
      createDataChannel(label, options) {
        assert.equal(label, 'diannow-files-v1');
        assert.equal(options.ordered, true);
        return channel;
      },
    }),
    addEventListener() {},
  };
  const document = {createElement: element, getElementById: () => toolbar};
  runInNewContext(source, {window, document, performance, setTimeout, clearTimeout, ArrayBuffer});
  toolbar.children[0].onclick();
  channel.readyState = 'open';
  channel.onopen();
  assert.deepEqual(sent.pop(), {type: 'list'});
  const [pick, tools, status, meter] = panel.children;
  assert.equal(pick.multiple, true);
  function choose(...contents) {
    pick.files = contents.map((text, i) => {
      const bytes = new TextEncoder().encode(text);
      return {
        name: '文件' + i + '.txt', size: bytes.length,
        slice(start, end) { return { arrayBuffer: async () => bytes.slice(start, end).buffer }; },
      };
    });
    pick.onchange();
    assert.equal(pick.value, '');
  }
  async function reply(data) {
    channel.onmessage({data: JSON.stringify(data)});
    await flush();
  }
  return {list:panel.children[4], choose, reply, sent, status, meter, upload: tools.children[0], channel};
}

// The queue must wait for each saved response, including for a zero-byte file.
const v = viewer();
const contents = ['第一件', '', 'third'];
v.choose(...contents);
for (const [i, text] of contents.entries()) {
  const name = '文件' + i + '.txt', size = Buffer.byteLength(text);
  assert.deepEqual(v.sent.splice(0), [{
    type: 'upload', name, size, batchIndex: i + 1, batchCount: contents.length,
  }]);
  assert.ok(v.status.textContent.includes((i + 1) + '/3'));
  assert.equal(v.upload.disabled, true);
  await v.reply({type: 'ready', folder});
  if (size) {
    assert.equal(new TextDecoder().decode(v.sent.shift()), text);
    await v.reply({type: 'ack', offset: size});
    assert.equal(v.meter.value, size);
    assert.ok(v.status.textContent.includes((i + 1) + '/3'));
  }
  assert.deepEqual(v.sent.splice(0), [{type: 'finish'}]);
  await v.reply({type: 'saved', name, folder});
}
assert.deepEqual(v.sent.splice(0), [{type: 'list'}]);
await v.reply({type:'list',files:[],folders:[{id:'test',name:folder}]});
assert.equal(v.list.children[0].children[0].textContent,folder);
v.list.children[0].onclick();
assert.deepEqual(v.sent.splice(0),[{type:'list',batch:'test'}]);
await v.reply({type:'list',files:[{name:'a',size:3,group:'批量接收'}],folder,batch:'test',offset:0,more:true});
v.list.children.at(-1).onclick();
assert.deepEqual(v.sent.splice(0),[{type:'list',batch:'test',offset:32}]);
v.list.children[0].onclick();
assert.deepEqual(v.sent.splice(0),[{type:'list'}]);
assert.ok(v.status.textContent.includes(folder));
assert.equal(v.upload.disabled, false);
assert.equal(v.meter.hidden, true);

// A single selection following a batch must retain the legacy wire format.
v.choose('abc');
assert.deepEqual(v.sent.shift(), {type: 'upload', name: '文件0.txt', size: 3});
await v.reply({type: 'ready'});
assert.equal(new TextDecoder().decode(v.sent.shift()), 'abc');
assert.deepEqual(v.sent.shift(), {type: 'finish'});
await v.reply({type: 'saved', name: '文件0.txt'});
assert.deepEqual(v.sent, [{type: 'list'}]);
assert.ok(v.status.textContent.includes('文件0.txt'));
assert.ok(!v.status.textContent.includes(folder));

// A legacy host must receive no file data when it cannot confirm a batch folder.
const legacy = viewer();
legacy.choose('a', 'b');
await legacy.reply({type: 'ready'});
assert.deepEqual(legacy.sent.map(x => x.type), ['upload']);
assert.equal(legacy.channel.readyState, 'closed');
assert.match(legacy.status.textContent, /刷新/);

// Do not silently split a selection across two folders.
for (const phase of ['ready', 'saved']) {
  const changed = viewer();
  changed.choose('a', 'b', 'c');
  await changed.reply({type: 'ready', folder});
  await changed.reply({type: 'saved', folder});
  changed.sent.length = 0;
  if (phase === 'saved') {
    await changed.reply({type: 'ready', folder});
    changed.sent.length = 0;
  }
  await changed.reply({type: phase, folder: 'another'});
  assert.equal(changed.channel.readyState, 'closed');
  assert.equal(changed.sent.length, 0);
}
console.log('PASS: batch order, progress, empty file, folder confirmation, single transfer and old host');
