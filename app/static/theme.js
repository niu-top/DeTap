(() => {
  const key = 'detap-theme';
  const root = document.documentElement;
  const apply = value => {
    root.dataset.theme = value === 'light' ? 'light' : 'dark';
    window.chrome?.webview?.postMessage('theme-' + root.dataset.theme);
    document.dispatchEvent(new Event('detap-theme-change'));
  };
  try { apply(localStorage.getItem(key)); } catch { apply('dark'); }
  let dialog;
  document.addEventListener('click', event => {
    if (!event.target.closest('[data-open-settings]')) return;
    if (!dialog) {
      dialog = document.createElement('dialog');
      dialog.className = 'modal app-settings';
      dialog.setAttribute('aria-labelledby', 'settings-title');
      dialog.innerHTML = `
        <form method="dialog">
          <header><h2 id="settings-title">设置</h2><button class="btn-sm" aria-label="关闭设置">✕</button></header>
          <fieldset><legend>外观</legend>
            <label><input type="radio" name="theme" value="light" data-theme-choice> 白天</label>
            <label><input type="radio" name="theme" value="dark" data-theme-choice> 黑夜</label>
          </fieldset>
          <section class="settings-device" aria-label="设备与模型">
            <button type="button" class="btn ghost" data-device-assess>设备与模型评估</button>
            <button type="button" class="btn ghost" data-model-sync>检查模型同步与更新</button>
            <p data-settings-result role="status" hidden></p>
          </section>
        </form>`;
      dialog.addEventListener('click', handleSettingsAction);
      document.body.append(dialog);
    }
    syncThemeChoices();
    dialog.showModal();
  });
  async function handleSettingsAction(event) {
    const button = event.target.closest('button[type="button"]');
    if (!button) return;
    const result = dialog.querySelector('[data-settings-result]');
    const assess = button.hasAttribute('data-device-assess');
    dialog.querySelectorAll('.settings-device button').forEach(item=>{ item.disabled = true; });
    result.hidden = false;
    result.textContent = assess ? '正在运行 CPU 与 GPU 分轨测试，可能需要几十秒…' : '正在检查…';
    try {
      const response = await fetch(assess ? '/api/device-assessment' : '/api/model-inventory', {cache:'no-store'});
      if (!response.ok) throw Error();
      const data = await response.json();
      if (assess) {
        const memory = data.ram_gib == null ? '内存未知' : `${data.ram_gib} GB 内存`;
        const describe = (name, value) => value.status === 'passed'
          ? name + ' 分轨实测通过，耗时 ' + value.elapsed_seconds + ' 秒。'
          : name + '：' + (value.detail || '没有测试结果。');
        const adapters = data.adapters?.length ? '检测到显卡：' + data.adapters.join('、') + '。' : '';
        result.textContent = describe('CPU',data.cpu) + ' ' + adapters + describe('GPU',data.gpu) +
          ' ' + data.logical_cores + ' 个逻辑处理器，' + memory + '，剩余 ' + data.free_gib +
          ' GB。测试使用 1 秒样本，耗时不等于整首歌的分析时间。';
      } else {
        const inventory = data.models.map(model=>`${model.name}：${model.installed ? '已安装' : '缺失'}`).join('，');
        result.textContent = inventory + '。当前内测包尚未连接模型更新源。';
      }
    } catch {
      result.textContent = '检查失败，请稍后重试。';
    } finally {
      dialog.querySelectorAll('.settings-device button').forEach(item=>{ item.disabled = false; });
    }
  }
  document.addEventListener('change', event => {
    if (!event.target.matches('[data-theme-choice]')) return;
    const theme = event.target.value;
    apply(theme);
    try { localStorage.setItem(key, theme); } catch {}
  });
  window.addEventListener('storage', event => {
    if (event.key === key || event.key === null) apply(event.newValue);
  });
  function syncThemeChoices() {
    dialog?.querySelectorAll('[data-theme-choice]').forEach(control => {
      control.checked = control.value === root.dataset.theme;
    });
  }
  document.addEventListener('detap-theme-change', syncThemeChoices);
})();
