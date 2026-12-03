// Streams the browser camera to /ws/camera as JPEG frames at the rate the server asks for.
import { cameraHello, encodeCameraFrame, type CameraServerMessage } from "./protocol";

export interface CameraStreamOptions {
  url: string;
  width?: number;
  height?: number;
  quality?: number;
  /** Reuse a camera stream that is already open (it is not stopped by ``stop()``). */
  stream?: MediaStream;
  onMessage?: (m: CameraServerMessage) => void;
  /** The socket closed (the caller may reconnect). */
  onClose?: () => void;
}

export class CameraStream {
  private ws: WebSocket | null = null;
  private stream: MediaStream | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private seq = 0;
  private fps = 10;
  private busy = false;
  readonly video: HTMLVideoElement;
  private readonly canvas: HTMLCanvasElement;

  constructor(private readonly opts: CameraStreamOptions) {
    this.video = document.createElement("video");
    this.video.muted = true;
    this.video.playsInline = true;
    this.canvas = document.createElement("canvas");
  }

  private owned = false;

  async start(): Promise<void> {
    const maxW = this.opts.width ?? 640;
    if (this.opts.stream) {
      this.stream = this.opts.stream;
    } else {
      this.stream = await navigator.mediaDevices.getUserMedia({ video: { width: maxW, height: this.opts.height ?? 480 }, audio: false });
      this.owned = true;
    }
    this.video.srcObject = this.stream;
    await this.video.play();
    // Keep the camera's aspect ratio; at most ``width`` pixels wide (detection needs ~14 px per tag).
    const vw = this.video.videoWidth || maxW;
    const vh = this.video.videoHeight || this.opts.height || 480;
    const scale = Math.min(1, maxW / vw);
    const width = Math.round(vw * scale);
    const height = Math.round(vh * scale);
    this.canvas.width = width;
    this.canvas.height = height;
    const ws = new WebSocket(this.opts.url);
    ws.binaryType = "arraybuffer";
    this.ws = ws;
    ws.onopen = () => ws.send(JSON.stringify(cameraHello(width, height, this.fps)));
    ws.onmessage = (ev) => {
      if (typeof ev.data !== "string") return;
      const m = JSON.parse(ev.data) as CameraServerMessage;
      if (m.type === "welcome" || m.type === "rate") {
        this.fps = m.fps;
        if (m.type === "welcome") this.schedule();
      }
      this.opts.onMessage?.(m);
    };
    ws.onclose = () => {
      this.stopTimer();
      if (this.ws === ws) this.opts.onClose?.();
    };
  }

  private schedule(): void {
    this.stopTimer();
    this.timer = setTimeout(() => void this.tick(), 1000 / this.fps);
  }

  private stopTimer(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  private async tick(): Promise<void> {
    const ws = this.ws;
    if (!ws || ws.readyState !== WebSocket.OPEN) return;
    // Skip a frame rather than queue one if the socket is backed up or encoding is slow.
    if (!this.busy && ws.bufferedAmount < 256 * 1024) {
      this.busy = true;
      const ctx = this.canvas.getContext("2d");
      ctx?.drawImage(this.video, 0, 0, this.canvas.width, this.canvas.height);
      const t = performance.now();
      const blob = await new Promise<Blob | null>((r) => this.canvas.toBlob(r, "image/jpeg", this.opts.quality ?? 0.7));
      if (blob) ws.send(encodeCameraFrame(this.seq++, t, new Uint8Array(await blob.arrayBuffer())));
      this.busy = false;
    }
    this.schedule();
  }

  stop(): void {
    this.stopTimer();
    const ws = this.ws;
    this.ws = null;
    ws?.close();
    if (this.owned) this.stream?.getTracks().forEach((t) => t.stop());
    this.video.srcObject = null;
    this.stream = null;
  }
}
