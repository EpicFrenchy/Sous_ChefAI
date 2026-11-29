// Single source of the product name: config/app.json (also read by the backend and the PWA build).
import app from "../../../config/app.json";

export const APP_NAME: string = app.name;
export const APP_CONFIG = app;
/** How often the shared recipe list polls for changes (ms). */
export const SYNC_INTERVAL_MS = 30_000;
