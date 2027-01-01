(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const message = text => { byId("message").textContent = text; };
  const fields = ["daily", "per_client", "concurrent"];
  let token = "", snapshot = null, timer, pending;
  function lock() {
    pending?.abort();
    clearTimeout(timer);
    token = "";
    snapshot = null;
    document.querySelectorAll("form").forEach(form => form.reset());
    byId("dashboard").hidden = true;
    byId("login").hidden = false;
    message("已鎖定。請重新輸入管理權杖。");
  }
  function display(data) {
    snapshot = data;
    byId("dashboard").hidden = false;
    byId("login").hidden = true;
    byId("date").textContent = data.day + " UTC";
    byId("mode").textContent = data.paused ? "已暫停" : "開放受理";
    for (const key of ["spent", "used", "remaining", "in_flight"]) {
      byId(key).textContent = data[key];
    }
    for (const key of fields) {
      byId(key).max = data.ceiling[key];
      byId("max_" + key).textContent = "（" + data.ceiling[key] + "）";
      byId(key).value = data.limits[key];
    }
    byId("paused").checked = data.paused;
    byId("confirm").value = "";
    clearTimeout(timer);
    timer = setTimeout(lock, 300000);
  }
  async function submit(command) {
    if (pending || !token) return;
    pending = new AbortController();
    const buttons = document.querySelectorAll("button:not(#lock)");
    buttons.forEach(button => { button.disabled = true; });
    const timeout = setTimeout(() => pending.abort(), 8000);
    try {
      const response = await fetch("/quota", {
        method: "POST", credentials: "omit", redirect: "error", cache: "no-store",
        signal: pending.signal, headers: {"Content-Type": "application/json", Authorization: "Bearer " + token},
        body: JSON.stringify(command)
      });
      if (!token) return;
      if (response.status === 403) {
        lock();
        message("無法授權。請確認管理權杖和本機網址。");
      } else if (response.status === 409) {
        message("有請求處理中或資料已變更。請重新整理後再操作。");
      } else if (!response.ok) {
        message("操作失敗。請檢查限額與本機資料庫。");
      } else {
        const data = await response.json();
        if (!token) return;
        display(data);
        message("資料已更新。五分鐘未操作將自動鎖定。");
      }
    } catch {
      if (token) message("連線中斷。請重新整理以確認目前設定。");
    } finally {
      if (!snapshot) token = "";
      clearTimeout(timeout);
      pending = null;
      buttons.forEach(button => { button.disabled = false; });
    }
  }
  byId("login").onsubmit = event => {
    event.preventDefault();
    if (pending) return;
    token = byId("password").value;
    byId("password").value = "";
    submit({action: "inspect"});
  };
  byId("config").onsubmit = event => {
    event.preventDefault();
    const command = {action: "configure", revision: snapshot.revision, paused: byId("paused").checked};
    for (const key of fields) command[key] = byId(key).valueAsNumber;
    submit(command);
  };
  byId("reset").onsubmit = event => {
    event.preventDefault();
    const {revision, day, spent} = snapshot;
    submit({action: "reset", revision, day, spent, confirm: byId("confirm").value});
  };
  byId("refresh").onclick = () => submit({action: "inspect"});
  byId("lock").onclick = lock;
  window.addEventListener("pagehide", lock);
})();
