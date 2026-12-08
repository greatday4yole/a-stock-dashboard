"use strict";

// 桌面盈亏组件在【交易日全天】显示（00:00–24:00）：交易日盘中正常刷新，盘前/
// 午休/收盘后/夜间展示最近一次数据（组件自带 stale 状态点，不伪造实时）。
// 非交易日（周末与法定节假日，由看板接口 market_phase 兜底）保持隐藏。
// 日期一律按上海时区判断，避免系统时区影响。
//
// 2026-12-08 调整：原实现只在 09:15–15:05 显示，收盘后组件自动消失；现改为
// 交易日全天可显示，仅非交易日隐藏（用户要求"交易日非交易时段也显示到桌面"）。

const HIDDEN_PHASES = Object.freeze(["weekend", "holiday", "non_trading"]);

function shanghaiClock(now = new Date()) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Shanghai",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).formatToParts(now).map((part) => [part.type, part.value]));
  return {
    weekday: parts.weekday,
    minutes: Number(parts.hour) * 60 + Number(parts.minute),
  };
}

// 交易日 = 周一至周五且接口未报告周末/节假日；与时间点无关（全天显示）。
// 相位未知（看板未连接等）时按工作日兜底：交易日仍应显示；节假日只能依赖
// 接口的 holiday 相位识别（与 chinese-calendar 缺失/年份不支持时的回退口径一致）。
function isTradingDay(now = new Date(), marketPhase = "") {
  const { weekday } = shanghaiClock(now);
  if (weekday === "Sat" || weekday === "Sun") return false;
  return !HIDDEN_PHASES.includes(String(marketPhase || "").toLowerCase());
}

function shouldDisplay(now = new Date(), marketPhase = "") {
  return isTradingDay(now, marketPhase);
}

module.exports = {
  HIDDEN_PHASES,
  shanghaiClock,
  isTradingDay,
  shouldDisplay,
};
