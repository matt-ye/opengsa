// 排程時間到，就替 matt-ye/opengsa 的 Threads workflow 按一次「Run workflow」（只產生草稿，不發文）。
const TOPIC_BY_DAY = { 1: "auto_mon", 3: "auto_wed", 5: "auto_fri" };

export function dispatchBody(scheduledTime) {
  const topic = TOPIC_BY_DAY[new Date(scheduledTime).getUTCDay()];
  // 不是排定的星期（手動測試時）一律試跑，不開草稿 Issue。
  return { ref: "main", inputs: { action: "draft", topic: topic || "deadlines", dry_run: topic ? "false" : "true" } };
}

export default {
  async scheduled(event, env) {
    const response = await fetch(
      "https://api.github.com/repos/matt-ye/opengsa/actions/workflows/threads-digest.yml/dispatches",
      {
        method: "POST",
        headers: {
          Authorization: `Bearer ${env.GITHUB_TOKEN}`,
          Accept: "application/vnd.github+json",
          "X-GitHub-Api-Version": "2022-11-28",
          "User-Agent": "opengsa-threads-trigger",
        },
        body: JSON.stringify(dispatchBody(event.scheduledTime)),
      },
    );
    // 失敗要丟出來，Cloudflare 才會把這次排程記成失敗；回應內容不含權杖。
    if (response.status !== 204) throw new Error(`GitHub dispatch ${response.status}: ${(await response.text()).slice(0, 200)}`);
  },
};
