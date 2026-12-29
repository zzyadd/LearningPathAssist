const API = "http://localhost:8000";
const $ = (id) => document.getElementById(id);
const status = (msg, cls) => {
  $("status").textContent = msg;
  $("status").className = cls || "";
};

// Pre-fill with the active tab's URL and any selected text.
chrome.tabs.query({ active: true, currentWindow: true }, async (tabs) => {
  const tab = tabs[0];
  if (!tab) return;
  $("url").value = tab.url && /^https?:/.test(tab.url) ? tab.url : "";
  try {
    const [res] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => String(window.getSelection() || "").slice(0, 4000),
    });
    if (res && res.result) $("text").value = res.result;
  } catch (e) { /* no selection / no permission — fine */ }
});

async function poll(jobId) {
  for (let i = 0; i < 120; i++) {
    await new Promise((r) => setTimeout(r, 1500));
    const r = await fetch(`${API}/api/jobs/${jobId}`);
    const j = await r.json();
    if (j.status === "done") return j.result;
    if (j.status === "failed" || j.status === "error")
      throw new Error(j.error || "job failed");
  }
  throw new Error("timed out");
}

$("send").onclick = async () => {
  const url = $("url").value.trim();
  const manual_text = $("text").value.trim();
  if (!url && !manual_text) { status("Add a URL or text first", "err"); return; }
  status("Sending…");
  $("send").disabled = true;
  try {
    const r = await fetch(`${API}/api/ingest`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url, manual_text }),
    });
    const j = await r.json();
    if (!r.ok || !j.ok) throw new Error(j.error || `HTTP ${r.status}`);
    status("Extracting… (heavy jobs can take a minute)");
    const result = await poll(j.job_id);
    const item = (result && (result.item || result)) || {};
    status(`✓ Added: ${item.title || "item"}`, "ok");
  } catch (e) {
    status(`✗ ${e.message} — is the server running?`, "err");
  } finally {
    $("send").disabled = false;
  }
};

$("open").onclick = () => chrome.tabs.create({ url: `${API}/` });
