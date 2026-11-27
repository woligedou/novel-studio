import { version } from '../../package.json'

// 加载页与工作台共用包版本，避免升级后两个入口显示不同版本。
export const APP_VERSION_LABEL = `Novel Studio v${version.replace(/\.0$/, '')} · 开发中`
