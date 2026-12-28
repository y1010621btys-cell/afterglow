// 接法 B 的最小例子：任何语言的后端（这里是 Node 18+），余温用自带服务器跑在旁边：
//   python -m afterglow.server --port 7788
const AG = process.env.AFTERGLOW_URL || "http://127.0.0.1:7788";
const H = process.env.AFTERGLOW_TOKEN ? { Authorization: "Bearer " + process.env.AFTERGLOW_TOKEN } : {};

// 1) 拼 system prompt 之前：这轮要不要递卡
async function afterglowCard(sessionId) {
  try {
    const r = await fetch(`${AG}/api/marks/card?ch=web&sid=${encodeURIComponent(sessionId)}`, { headers: H });
    const j = await r.json();
    return j.inject ? j.text : "";
  } catch { return ""; }          // 余温不在线就当没有，不影响聊天
}

// 2) AI 回完之后：把这一轮喂进去
async function afterglowFeed(userText, aiText) {
  try {
    await fetch(`${AG}/api/marks/feed`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...H },
      body: JSON.stringify({ user: userText, ai: aiText }),
    });
  } catch {}
}

module.exports = { afterglowCard, afterglowFeed };
