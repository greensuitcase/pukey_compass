/** 酒鬼女神军师 Hosted UI：只读局面 + 目标/盯盘控制，不做任何自动操作。 */

import { useEffect, useState } from "@neko/plugin-ui"
import type { PluginSurfaceProps } from "@neko/plugin-ui"

type HandItem = { name?: string; level?: string; req?: number | null; dim?: boolean }

type Payload = {
  ok?: boolean
  running?: boolean
  goal?: string
  phase?: string
  femme?: number | null
  femme_cap?: number | null
  you?: number | null
  you_cap?: number | null
  overkill?: number | null
  gap?: number | null
  cups?: (number | null)[]
  hand?: HandItem[]
  rules?: string | null
  advice?: string[]
  summary?: string
  dataset?: { count?: number; path?: string }
  hud_source?: string
  hud_cache_at?: string
  hud_needs_check?: boolean
  ocr_mode?: string
  ocr_mode_set?: string
  auto_peek?: boolean
  advice_interval?: number
  updated?: number | null
  heartbeat_at?: string | null
  heartbeat_age?: number | null
  stale?: boolean
}

const REFRESH_MS = 6000

const PANEL_STYLES = `
  .pc-page { display: flex; flex-direction: column; gap: 14px; padding: 2px 2px 8px; }
  .pc-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
  .pc-card { border: 1px solid rgba(255,255,255,0.10); border-radius: 12px; padding: 14px 16px; background: rgba(255,255,255,0.03); }
  .pc-stats { display: flex; align-items: flex-start; gap: 30px; row-gap: 14px; flex-wrap: wrap; }
  .pc-stat { min-width: 120px; }
  .pc-label { font-size: 12px; opacity: 0.62; letter-spacing: 0.4px; margin-bottom: 6px; line-height: 1.5; display: block; }
  .pc-big { font-size: 28px; font-weight: 700; line-height: 1.3; font-variant-numeric: tabular-nums; }
  .pc-cap { font-size: 14px; opacity: 0.6; }
  .pc-chip { display: inline-flex; align-items: center; gap: 6px; padding: 3px 9px; border-radius: 999px; border: 1px solid rgba(255,255,255,0.14); font-size: 13px; line-height: 1.5; }
  .pc-chip-on { border-color: #3ecf8e; }
  .pc-chip-dim { opacity: 0.4; text-decoration: line-through; }
  .pc-btn { border: 1px solid rgba(255,255,255,0.18); background: rgba(255,255,255,0.08); color: inherit; border-radius: 9px; padding: 7px 14px; cursor: pointer; font-size: 13px; }
  .pc-btn-primary { border: 1px solid #e0417d; background: #e0417d; color: #fff; border-radius: 9px; padding: 7px 14px; cursor: pointer; font-size: 13px; font-weight: 600; }
  .pc-hint { font-size: 12px; opacity: 0.55; }
  .pc-bad { color: #ff8a8a; font-size: 12px; }
  .pc-warn { color: #ffd27a; }
  .pc-cups { margin-top: 22px; gap: 14px; }
  .pc-hand { margin-top: 10px; gap: 8px; }
  .pc-advice { margin: 8px 0 0 18px; padding: 0; line-height: 1.7; }
  .pc-ocr-note { line-height: 1.75; margin-top: 10px; }
  .pc-mt6 { margin-top: 6px; }
  .pc-green { color: #3ecf8e; }
`

function fmt(n: number | null | undefined) {
  return n === null || n === undefined ? "?" : String(n)
}

export default function PukeyCompassPanel(props: PluginSurfaceProps<Payload>) {
  const state = (props.state || {}) as Payload
  const api = props.api
  const [busy, setBusy] = useState("")
  const [err, setErr] = useState("")

  useEffect(() => {
    if (!api?.refresh) return
    const timer = setInterval(() => {
      if (document.hidden) return
      api.refresh().catch(() => {})
    }, REFRESH_MS)
    return () => clearInterval(timer)
  }, [api])

  const call = async (id: string, args: Record<string, unknown> = {}) => {
    if (!api?.call) return
    setBusy(id)
    setErr("")
    try {
      await api.call(id, args)
      await api.refresh?.()
    } catch (e) {
      setErr(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy("")
    }
  }

  const running = state.running === true
  const stale = state.stale === true
  const hbAge = state.heartbeat_age
  const goal = state.goal || "普通"
  const femme = fmt(state.femme)
  const you = fmt(state.you)
  const gap = state.gap
  const hand = state.hand || []
  const cups = state.cups || []
  const advice = state.advice || []
  const count = state.dataset?.count ?? 0

  return (
    <div className="pc-page">
      <style>{PANEL_STYLES}</style>
      <div className="pc-row">
        <span className={running ? "pc-chip pc-chip-on" : "pc-chip"}>{running ? "盯盘中" : "已停止"}</span>
        <span className="pc-chip">目标：{goal}</span>
        {state.phase ? <span className="pc-chip">{state.phase}</span> : null}
        <span className="pc-hint">数据每 {REFRESH_MS / 1000}s 刷新 · 默认只读（半自动在下方「半自动操作」里，默认关）</span>
        {stale ? (
          <span className="pc-bad">
            心跳已停{hbAge != null ? ` ${hbAge}s` : ""}：插件可能没在运行——去插件管理里重新打开/重载它
          </span>
        ) : hbAge != null ? (
          <span className="pc-hint">心跳 {hbAge}s 前</span>
        ) : null}
      </div>

      <div className="pc-card">
        <div className="pc-stats">
          <div className="pc-stat">
            <div className="pc-label">她</div>
            <div className="pc-big">
              {femme}
              <span className="pc-cap"> / {fmt(state.femme_cap)}</span>
            </div>
          </div>
          <div className="pc-stat">
            <div className="pc-label">你</div>
            <div className="pc-big">
              {you}
              <span className="pc-cap"> / {fmt(state.you_cap)}</span>
            </div>
          </div>
          <div className="pc-stat">
            <div className="pc-label">超醉线</div>
            <div className="pc-big">{fmt(state.overkill)}</div>
          </div>
          <div className="pc-stat">
            <div className="pc-label">还差</div>
            <div className={gap === 0 ? "pc-big pc-green" : "pc-big"}>{gap === null || gap === undefined ? "?" : gap}</div>
          </div>
        </div>

        {state.hud_needs_check ? (
          <div className="pc-hint pc-mt6 pc-warn">
            当前醉意还没读到：在游戏里点一下「查看状态」，把 她/你/上限 四个数露出来——我读到一次就会记住这一轮。
          </div>
        ) : null}
        {state.hud_source === "cache" && state.hud_cache_at ? (
          <div className="pc-hint pc-mt6">当前醉意来自 {state.hud_cache_at} 的「查看状态」（同一回合内有效，喝过酒就作废）。</div>
        ) : null}
        <div className="pc-row pc-cups">
          <span className="pc-label">这轮三杯（左→右）</span>
          {cups.map((c, i) => (
            <span key={i} className="pc-chip">
              {fmt(c)}
            </span>
          ))}
        </div>
        {state.rules ? <div className="pc-hint pc-mt6">规则：{state.rules}</div> : null}
      </div>

      <div className="pc-card">
        <div className="pc-row">
          <span className="pc-label">手牌</span>
          <span className="pc-hint">{hand.length ? `${hand.length} 张` : "还没读到（盯盘后自动识别）"}</span>
        </div>
        <div className="pc-row pc-hand">
          {hand.map((h, i) => (
            <span key={i} className={h.dim ? "pc-chip pc-chip-dim" : "pc-chip"}>
              {h.name || "?"}
              {h.level ? ` ${h.level}` : ""}
              {h.req !== null && h.req !== undefined ? ` · 需${h.req}` : ""}
            </span>
          ))}
        </div>
      </div>

      <div className="pc-card">
        <div className="pc-label">建议</div>
        {advice.length ? (
          <ul className="pc-advice">
            {advice.map((a, i) => (
              <li key={i}>{a}</li>
            ))}
          </ul>
        ) : (
          <div className="pc-hint pc-mt6">{state.summary || "点「看当前局面」读一次。"}</div>
        )}
      </div>

      <div className="pc-row">
        <button className="pc-btn-primary" disabled={!!busy} onClick={() => call("snapshot")}>
          {busy === "snapshot" ? "读取中…" : "看当前局面"}
        </button>
        <button className="pc-btn" disabled={!!busy} onClick={() => call("advice")}>
          给点建议
        </button>
        {running ? (
          <button className="pc-btn" disabled={!!busy} onClick={() => call("stop_watch")}>
            停止盯盘
          </button>
        ) : (
          <button className="pc-btn" disabled={!!busy} onClick={() => call("start_watch", { interval: 5 })}>
            开始盯盘
          </button>
        )}
        <button className="pc-btn" disabled={!!busy} onClick={() => call("set_goal", { mode: goal === "超醉" ? "普通" : "超醉" })}>
          切到{goal === "超醉" ? "普通" : "超醉"}
        </button>
        <button className="pc-btn" disabled={!!busy} onClick={() => call("export_logs")}>
          导出日志
        </button>
        <span className="pc-hint">数据集 {count} 轮</span>
      </div>

      <div className="pc-card">
        <div className="pc-row">
          <span className="pc-label">OCR 档位</span>
          {([
            ["balanced", "均衡（默认）"],
            ["fast", "极速"],
            ["auto", "自动"],
          ] as [string, string][]).map(([m, label]) => (
            <button
              key={m}
              disabled={!!busy}
              className={state.ocr_mode_set === m ? "pc-btn-primary" : "pc-btn"}
              onClick={() => call("set_ocr_mode", { mode: m })}
            >
              {busy === "set_ocr_mode" && state.ocr_mode_set === m ? "切换中…" : label}
            </button>
          ))}
          {state.ocr_mode && state.ocr_mode !== state.ocr_mode_set ? (
            <span className="pc-hint">运行中实际：{state.ocr_mode}</span>
          ) : null}
        </div>
        <div className="pc-hint pc-ocr-note">
          <div>· <b>均衡</b>（默认）：整帧 OCR + HUD 字形 + 三瓶 + 牌面细读，信息最全、慢一点。</div>
          <div>· <b>极速</b>：整帧缩到 1600 宽，跳过牌面细读、重掷费 OCR、三瓶多阈值循环——最省时间（牌面/说明不读）。</div>
          <div>· <b>自动</b>：按每帧实测耗时自动升降档——连续 3 帧 &gt; 6 秒降到极速，连续 3 帧 &lt; 1.5 秒升回均衡。</div>
        </div>
      </div>

      <div className="pc-card">
        <div className="pc-row">
          <span className="pc-label">半自动操作</span>
          <button
            className={state.auto_peek ? "pc-btn-primary" : "pc-btn"}
            disabled={!!busy}
            onClick={() => call("set_auto_peek", { on: !state.auto_peek })}
          >
            {busy === "set_auto_peek" ? "切换中…" : `自动查看状态：${state.auto_peek ? "开" : "关"}`}
          </button>
          <button className="pc-btn" disabled={!!busy} onClick={() => call("apply_pick")}>
            {busy === "apply_pick" ? "发送中…" : "一键按建议选杯"}
          </button>
        </div>
        <div className="pc-hint pc-ocr-note">
          <div>· <b>自动查看状态</b>（默认关）：选杯屏读不到 4 个当前值时，插件会往游戏窗口点「查看状态」，等 0.9 秒重读，再点「返回」。坐标按 1600×1000 换算——窗口尺寸/缩放变了可能点偏；25 秒最多一次；只在盯盘时生效。</div>
          <div>· <b>一键按建议选杯</b>：只能用在「选吧」那一屏；照上面的建议发 ←/→ 高亮 + Enter，<b>不回头验证高亮落在哪个杯上</b>——按完抬头看一眼游戏。</div>
          <div>· 两者都用窗口消息（PostMessage），不移动系统鼠标；可能被游戏忽略或需要悬停一次——所以默认留手，不用时会看到「只读」。</div>
        </div>
      </div>

      {err ? <div className="pc-bad">{err}</div> : null}
    </div>
  )
}
