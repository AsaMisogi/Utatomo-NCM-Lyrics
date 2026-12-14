/* 只识别两个已知播放器，不接管事件、不保存旧组件，也不拿其它页面的音视频控件兜底。
 * 读取、发指令和定位后的二次确认都经由 read() 取得同一适配器及当时的控件。
 */
(() => {
  const playSelector = '[data-testid="tid_playbar_play_btn"]';
  function metadata(track) {
    const id = String(track.id ?? track.songId ?? '');
    const songId = /^[1-9]\d{0,19}$/.test(id) ? id : '';
    const title = track.name || track.title || '';
    const artist = (track.artists || track.ar || []).map(a => a.name).join(' / ') || track.artist?.name || '';
    const album = (track.album || track.al || {}).name || '';
    return {songId, title, artist, album, identity: songId || (title ? [title, artist, album].join('|') : '')};
  }
  function react3() {
    const footer = document.querySelector('footer');
    const input = footer?.querySelector('input[type="range"]');
    if (!input) return null;
    const key = Object.keys(input).find(k => k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance'));
    let fiber = input[key], root = fiber;
    while (root?.return) root = root.return;
    if (root?.stateNode?.current && root.stateNode.current !== root && fiber?.alternate) fiber = fiber.alternate;
    for (let depth = 0; fiber && depth < 24; depth++, fiber = fiber.return) {
      const props = fiber.memoizedProps;
      if (!props?.curTrack || typeof props.dispatch !== 'function') continue;
      const duration = Number(input.max) * 1000, position = Number(input.value) * 1000;
      const button = footer.querySelector(playSelector);
      const icon = button?.querySelector('[role="img"]')?.getAttribute('aria-label');
      const track = metadata(props.curTrack);
      const hasTimeline = Number.isFinite(duration) && duration > 0 && Number.isFinite(position);
      return {props, button, state: {...track, connected: true, transport: 'client',
        adapter: 'react3', precision: 'exact', canPlaySong: true, hasTimeline,
        position: hasTimeline ? position : 0, duration: hasTimeline ? duration : 0,
        playing: icon === 'pause', canSeek: hasTimeline && !input.disabled, canPlay: !!button,
        canRate: false, rate: 1, localAudio: props.curPlaying?.playFile || ''}};
    }
    return null;
  }

  function milliseconds(node) {
    const parts = (node?.textContent || '').trim().split(':');
    if (parts.length < 2 || parts.length > 3 || parts.some(s => !/^\d+$/.test(s))) return 0;
    return parts.reduce((t, n) => t * 60 + Number(n), 0) * 1000;
  }
  function clickable(node) {
    if (!node || node.disabled || node.hidden || typeof node.click !== 'function') return false;
    const rect = node.getBoundingClientRect();
    const style = getComputedStyle(node);
    return rect.width > 0 && rect.height > 0 && style.display !== 'none' &&
      style.visibility !== 'hidden' && style.visibility !== 'collapse' && style.pointerEvents !== 'none';
  }
  function currentTrack(total) {
    // 2.10.x 的容器名随构建变化。只查一层容器的「正在播放」键，绝不遍历歌曲列表。
    const store = window.dc?.track;
    if (!store) return null;
    const keys = ['uN', 'q9', ...Object.keys(store).filter(k => /^[a-zA-Z]\w{0,2}$/.test(k))];
    for (const key of new Set([...keys, null])) {
      const active = (key === null ? store : store[key])?.['track-playing'];
      const entry = active?.data ?? active?.value ?? active;
      const track = entry?.track ?? entry;
      if (!track || !(track.name || track.title)) continue;
      const duration = Number(track.duration || track.dt || entry.duration || 0);
      // 切歌时播放条和数据缓存可能错开一帧。秒级显示允许舍入，明显不一致时不冒认旧歌。
      if (total && duration > 0 && Math.abs(total - duration) > 2000) continue;
      return {track, duration: duration > 0 && Number.isFinite(duration) ? duration : total};
    }
    return null;
  }
  function desktop2() {
    const root = document.querySelector('#main-player');
    if (!root) return null;
    const get = s => root.querySelector(s);
    const bar = get('.prg'), now = get('time.now'), all = get('time.all');
    const play = get('.btnp-play'), pause = get('.btnp-pause');
    if (!bar && !now && !all && !play && !pause) return null;
    const state = {connected: true, transport: 'client', adapter: 'desktop2', precision: 'approx',
      canPlaySong: false, canRate: false, rate: 1, localAudio: '', identity: '', title: '', artist: '',
      songId: '', duration: 0, position: 0, hasTimeline: false, canSeek: false, canPlay: false, playing: false};
    const current = currentTrack(milliseconds(all));
    if (!current) return {state: {...state, idle: true}};
    const {track, duration} = current;
    const rail = get('.prg .track') || bar?.querySelector?.('.track') || bar;
    const fill = get('.prg .has') || bar?.querySelector?.('.has');
    const box = rail?.getBoundingClientRect();
    const width = box?.width || 0;
    const raw = (fill?.style?.width || (fill && getComputedStyle(fill).width) || '').trim();
    const match = /^(\d+(?:\.\d+)?|\.\d+)(%|px)$/.exec(raw);
    let position = milliseconds(now);
    if (duration && width > 0 && match && Number(match[1]) > 0 && fill.getBoundingClientRect?.().width !== 0) {
      const fraction = Number(match[1]) / (match[2] === '%' ? 100 : width);
      if (fraction <= 1) position = fraction * duration;
    }
    const canPause = clickable(pause), canResume = clickable(play);
    const playing = canPause !== canResume ? canPause : window.player?.playState === 'play';
    const button = playing ? (canPause && pause) : (canResume && play);
    return {rail, box, button, state: {...state, ...metadata(track), duration, playing,
      position: Math.min(duration, position), hasTimeline: duration > 0,
      canPlay: !!button, canSeek: duration > 0 && width > 0 && box.height > 0}};
  }

  function read() { return react3() || desktop2(); }
  function snapshot() { return read()?.state || null; }
  function probe() {
    const react = react3(), desktop = desktop2(), state = (react || desktop)?.state;
    return {react3Matched: !!react, desktop2Matched: !!desktop, hasPlayer: !!state,
      hasTimeline: !!state?.hasTimeline, canSeek: !!state?.canSeek,
      canPlay: !!state?.canPlay, canPlaySong: !!state?.canPlaySong};
  }
  function check(p, identity, adapter) {
    if (!p || (identity && p.state.identity !== identity) || (adapter && p.state.adapter !== adapter))
      throw Error('歌曲已切换，请重试操作。');
  }
  function click(p) {
    if (!p.state.canPlay) throw Error('当前播放按钮不可用。');
    p.button.click();
  }
  async function command(name, value, expectedIdentity, expectedAdapter) {
    const p = read();
    check(p, expectedIdentity, expectedAdapter);
    const state = p.state;
    if (name === 'playSong') {
      if (!state.canPlaySong) throw Error('旧版网易云暂不支持从曲库切歌，请在网易云中选择歌曲。');
      if (!/^[1-9]\d{0,19}$/.test(String(value))) throw Error('歌曲 ID 无效。');
      // 只派发播放动作，不经启动协议激活窗口。实际播放仍由后续快照确认。
      await p.props.dispatch({type:'async:action/onWebMessage', payload:{message:{cmd:'play',type:'song',id:String(value)}}});
      return true;
    }
    if (!state.identity) throw Error('请先在网易云选择歌曲。');
    if (name === 'seek' || name === 'seekAndPlay') {
      if (!state.canSeek || !Number.isFinite(value)) throw Error('当前歌曲不可跳转。');
      const target = Math.max(0, Math.min(state.duration, value));
      if (state.adapter === 'react3') {
        await p.props.dispatch({type: 'playing/setPlayingPosition', payload: {duration: target / 1000}});
      } else {
        const {left, top, width, height} = p.box;
        const point = {bubbles: true, cancelable: true, view: window,
          clientX: left + target / state.duration * width, clientY: top + height / 2, button: 0};
        for (const type of ['mousedown', 'mouseup', 'click']) {
          check(read(), state.identity, state.adapter);
          p.rail.dispatchEvent(new MouseEvent(type, {...point, buttons: type === 'mousedown' ? 1 : 0}));
        }
        if (name === 'seekAndPlay') await new Promise(resolve => setTimeout(resolve, 100));
      }
      if (name === 'seekAndPlay') {
        // 第二阶段重新查按钮；定位可能自行恢复播放，也可能已换歌、重建了播放条。
        const latest = read();
        check(latest, state.identity, state.adapter);
        if (!latest.state.playing) click(latest);
      }
    } else if (name === 'toggle' || name === 'pause') {
      if (name === 'toggle' || state.playing) click(p);
    } else throw Error('客户端暂不支持此操作。');
    return true;
  }
  window.__utatomoClient = {snapshot, command, probe};
  return snapshot();
})()
