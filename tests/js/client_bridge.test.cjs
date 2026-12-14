/* 直接运行正式脚本。只构造两个播放器的已知节点，不启动浏览器或网易云。 */
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const script = fs.readFileSync(path.join(__dirname, '../../utatomo/client_bridge.js'), 'utf8');

function fixture() {
  const calls = [], elements = {}, pending = [];
  const track = {id: 123, name: '私有曲名', artists: [{name: '歌手'}], duration: 240000};
  const store = {uN: {'track-playing': {track}}};
  Object.defineProperty(store.uN, 'track_history-list', {get() { throw Error('禁止读取历史'); }});
  const window = {dc: {track: store}, player: {}};
  const root = {querySelector: selector => elements[selector] || null};
  const document = {querySelector: selector => selector === '#main-player' ? root : null};
  function node(selector, width, height) {
    const box = {left: 20, top: 10, width, height};
    return elements[selector] = {box, style: {}, getBoundingClientRect: () => box,
      click: () => calls.push(selector), dispatchEvent: event => calls.push(event)};
  }
  const bar = node('.prg', 400, 12), rail = node('.prg .track', 400, 12);
  const fill = node('.prg .has', 100, 12);
  fill.style.width = '25%';
  const play = node('.btnp-play', 28, 28), pause = node('.btnp-pause', 28, 28);
  pause.style.display = 'none';
  elements['time.now'] = {textContent: '00:32'};
  elements['time.all'] = {textContent: '04:00'};
  class MouseEvent { constructor(type, options) { Object.assign(this, options, {type}); } }
  const context = {document, window, MouseEvent, getComputedStyle: n => n.style,
    setTimeout: callback => pending.push(callback)};
  vm.runInNewContext(script, context);
  return {window, document, store, track, bar, rail, fill, play, pause, calls, elements, pending,
    api: window.__utatomoClient};
}

test('2.x 百分比、像素、零宽和时长交叉核对', () => {
  const {api, fill, rail, track, elements} = fixture();
  const state = api.snapshot();
  assert.equal(state.adapter, 'desktop2');
  assert.equal(state.precision, 'approx');
  assert.equal(state.canPlaySong, false);
  assert.equal(state.position, 60000);
  fill.style.width = '50px';
  assert.equal(api.snapshot().position, 30000);
  fill.style.width = '0px';
  assert.equal(api.snapshot().position, 32000);
  fill.style.width = '20%';
  fill.box.width = 0;
  assert.equal(api.snapshot().position, 32000);
  fill.box.width = 80;
  rail.box.width = 0;
  assert.equal(api.snapshot().position, 32000);
  assert.equal(api.snapshot().canSeek, false);
  delete elements['.prg .track'];
  assert.equal(api.snapshot().position, 48000);
  delete track.duration;
  assert.equal(api.snapshot().duration, 240000);
  track.duration = 100000;
  assert.equal(api.snapshot().idle, true);
  elements['time.all'].textContent = '--:--';
  assert.equal(api.snapshot().duration, 100000);
});

test('2.x 无活跃条目绝不回退历史；识别 q9；探测不带私人信息', async () => {
  const {api, store, track, calls} = fixture();
  delete store.uN['track-playing'];
  assert.equal(api.snapshot().identity, '');
  assert.equal(api.snapshot().idle, true);
  await assert.rejects(api.command('toggle', 0, '123'));
  store.q9 = {'track-playing': track};
  assert.equal(api.snapshot().songId, '123');
  assert.deepEqual({...api.probe()}, {react3Matched: false, desktop2Matched: true, hasPlayer: true,
    hasTimeline: true, canSeek: true, canPlay: true, canPlaySong: false});
  await assert.rejects(api.command('playSong', '456', '123'), /旧版网易云/);
  assert.deepEqual(calls, []);
});

test('2.x 按钮可见性、隐藏按钮与播放状态分离', async () => {
  const {api, window, play, pause, calls} = fixture();
  assert.equal(api.snapshot().playing, false);
  await api.command('toggle', 0, '123');
  assert.deepEqual(calls, ['.btnp-play']);
  play.style.visibility = 'hidden';
  window.player.playState = 'play';
  assert.equal(api.snapshot().playing, true);
  assert.equal(api.snapshot().canPlay, false);
  pause.style.display = 'block';
  assert.equal(api.snapshot().canPlay, true);
  pause.box.height = 0;
  assert.equal(api.snapshot().canPlay, false);
  pause.box.height = 20;
  pause.box.width = 0;
  window.player.playState = 'pause';
  assert.equal(api.snapshot().playing, false);
  await assert.rejects(api.command('toggle', 0, '123'));
  assert.equal(calls.length, 1);
});

test('定位按轨道几何派发事件，等待后仅在仍暂停时恢复', async () => {
  const {api, calls, pending, play, pause} = fixture();
  const first = api.command('seekAndPlay', 60000, '123');
  assert.deepEqual(calls.map(e => e.type), ['mousedown', 'mouseup', 'click']);
  assert.equal(calls[0].clientX, 120);
  assert.equal(calls[0].clientY, 16);
  pending.shift()();
  await first;
  assert.equal(calls.pop(), '.btnp-play');
  const second = api.command('seekAndPlay', 5000, '123');
  play.style.display = 'none';
  pause.style.display = 'block';
  pending.shift()();
  await second;
  assert.equal(calls.length, 6);
});

test('2.x 非数字身份在派发前和恢复前均检查', async () => {
  const {api, track, calls, pending} = fixture();
  delete track.id;
  const identity = api.snapshot().identity;
  assert.ok(identity);
  await assert.rejects(api.command('seek', 2000, 'old'));
  assert.equal(calls.length, 0);
  const request = api.command('seekAndPlay', 2000, identity);
  track.name = '另一首';
  pending.shift()();
  await assert.rejects(request, /切换/);
  assert.equal(calls.length, 3);
});

test('3.x 优先使用 React，禁止切换适配器或控制新歌', async () => {
  const {api, document, calls} = fixture();
  const actions = [];
  const props = {curTrack: {id: 77, name: '曲目'}, dispatch: async a => actions.push(a)};
  const input = {max: '250', value: '5', __reactFiber_test: {memoizedProps: props}};
  const button = {querySelector: () => ({getAttribute: () => 'play'}), click: () => actions.push('play')};
  const footer = {querySelector: s => s === 'input[type="range"]' ? input : button};
  const original = document.querySelector;
  document.querySelector = s => s === 'footer' ? footer : original(s);
  const state = api.snapshot();
  assert.equal(state.adapter, 'react3');
  assert.equal(state.precision, 'exact');
  assert.equal(state.canPlaySong, true);
  assert.equal(state.position, 5000);
  await assert.rejects(api.command('playSong', 42, 'stale'));
  await assert.rejects(api.command('seek', 42, '77', 'desktop2'));
  await api.command('playSong', 42, '77');
  assert.equal(actions[0].payload.message.id, '42');
  await api.command('seekAndPlay', 2000, '77');
  assert.equal(actions[1].payload.duration, 2);
  assert.equal(actions[2], 'play');
  props.dispatch = async () => { props.curTrack.id = 99; };
  await assert.rejects(api.command('seekAndPlay', 2000, '77'), /切换/);
  assert.equal(actions.length, 3);
  assert.equal(calls.length, 0);
});
