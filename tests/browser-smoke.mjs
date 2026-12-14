// Real Chrome, fake microphone. Uses a disposable profile beneath the repository.
import {spawn} from "node:child_process";
import {mkdtempSync, mkdirSync, readFileSync, rmSync} from "node:fs";
import assert from "node:assert/strict";
import {setTimeout as delay} from "node:timers/promises";

const python = process.env.TEST_PYTHON || ".venv-test/bin/python";
const chrome = process.env.CHROME || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
mkdirSync("runs", {recursive: true});
const profile = mkdtempSync("runs/chrome-");
const fixture = spawn(python, ["-m", "tests.browser_fixture"], {stdio: ["ignore", "pipe", "inherit"]});
let browser;
let ws;

async function until(fn, error) {
  for (let i = 0; i < 150; i++) {
    const result = await fn();
    if (result) return result;
    await delay(50);
  }
  throw new Error(error);
}

function waitForExit(child) {
  if (!child || child.exitCode != null || child.signalCode != null) return Promise.resolve();
  child.kill();
  return new Promise((resolve) => {
    const timer = setTimeout(() => { child.kill("SIGKILL"); resolve(); }, 2000);
    child.once("exit", () => { clearTimeout(timer); resolve(); });
  });
}

try {
  let fixturePort;
  fixture.stdout.on("data", data => { fixturePort = Number(data.toString().trim()); });
  await until(() => fixturePort, "Mock server did not open");
  browser = spawn(chrome, [
    "--headless=new", "--user-data-dir=" + profile, "--remote-debugging-port=0",
    "--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream",
    "--host-resolver-rules=MAP bugsy-blocked.test 127.0.0.1, MAP bugsy-http.test 127.0.0.1",
    "--unsafely-treat-insecure-origin-as-secure=http://bugsy-http.test:" + fixturePort,
    "--no-proxy-server", "--disable-background-networking", "--no-first-run", "--no-default-browser-check", "about:blank",
  ], {stdio: "ignore"});
  browser.on("error", error => { console.error(error.message); });
  const debugPort = await until(() => {
    try {
      return Number(readFileSync(profile + "/DevToolsActivePort", "utf8").split("\n")[0]);
    } catch {
      return false;
    }
  }, "Chrome did not open DevTools");
  const tabs = await fetch("http://127.0.0.1:" + debugPort + "/json/list").then(r => r.json());
  ws = new WebSocket(tabs.find(tab => tab.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {
    ws.addEventListener("open", resolve, {once: true});
    ws.addEventListener("error", reject, {once: true});
  });
  let seq = 0;
  const pending = new Map();
  ws.addEventListener("message", ({data}) => {
    const message = JSON.parse(data);
    const request = pending.get(message.id);
    if (request) {
      pending.delete(message.id);
      if (message.error) request.reject(new Error(message.error.message));
      else request.resolve(message.result);
    }
  });
  const command = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++seq;
    pending.set(id, {resolve, reject});
    ws.send(JSON.stringify({id, method, params}));
  });
  const evaluate = async (expression, userGesture = false) => {
    const response = await command("Runtime.evaluate", {expression, userGesture, returnByValue: true});
    if (response.exceptionDetails) throw new Error(response.exceptionDetails.text);
    return response.result.value;
  };
  await command("Page.navigate", {url: "http://bugsy-blocked.test:" + fixturePort});
  await until(() => evaluate("document.querySelector('#mic-status')?.textContent.includes('HTTP address')"),
    "The insecure origin did not show a microphone status");
  assert.equal(await evaluate("document.querySelector('#enable-mic').disabled"), true);
  assert.equal(await evaluate("document.querySelector('#start').disabled"), true);
  await command("Page.navigate", {url: "http://bugsy-http.test:" + fixturePort});
  await until(() => evaluate("!document.querySelector('#enable-mic')?.disabled && window.isSecureContext"),
    "Chrome did not enable microphone access for the test origin");
  await evaluate("document.querySelector('#enable-mic').click()", true);
  await until(() => evaluate("document.querySelector('#mic-status')?.textContent === 'Microphone access granted.'"),
    "The microphone button did not request access");
  assert.equal(await evaluate("document.querySelector('#connection').textContent"), "Disconnected");
  await evaluate("document.querySelector('#start').click()", true);
  await until(() => evaluate("document.querySelector('#connection').textContent === 'Connected'"), "Call never connected");
  await until(() => evaluate("document.body.textContent.includes('Your synthetic device is connected.')"), "Call did not recover after interruption");
  assert.ok(await evaluate("document.body.textContent.includes('Interrupted')"));
  assert.ok(await evaluate("document.querySelector('#tools').textContent.includes('Completed')"));
  await evaluate("document.querySelector('#mute').click()", true);
  assert.equal(await evaluate("document.querySelector('#mute').getAttribute('aria-pressed')"), "true");
  await evaluate("document.querySelector('#stop').click()", true);
  assert.equal(await evaluate("document.querySelector('#connection').textContent"), "Disconnected");
  console.log("Chrome smoke passed: HTTP microphone restriction, explicit microphone access, duplex, interruption, tools, mute and stop");
} finally {
  if (ws?.readyState === WebSocket.OPEN && browser?.exitCode == null) {
    ws.send(JSON.stringify({id: 99999, method: "Browser.close"}));
    await delay(250);
  }
  ws?.close();
  await Promise.all([waitForExit(browser), waitForExit(fixture)]);
  rmSync(profile, {force: true, recursive: true, maxRetries: 8, retryDelay: 150});
}
