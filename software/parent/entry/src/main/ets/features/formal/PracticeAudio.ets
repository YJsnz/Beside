import { audio } from '@kit.AudioKit';
import { abilityAccessCtrl, common, Permissions } from '@kit.AbilityKit';

const RATE: number = 16000;
const MAX_PCM: number = RATE * 2 * 10;

function ascii(view: DataView, offset: number, text: string): void {
  for (let i = 0; i < text.length; i++) { view.setUint8(offset + i, text.charCodeAt(i)); }
}

function wav(pcm: Uint8Array, length: number): ArrayBuffer {
  const result = new ArrayBuffer(44 + length);
  const view = new DataView(result);
  ascii(view, 0, 'RIFF'); view.setUint32(4, 36 + length, true); ascii(view, 8, 'WAVE');
  ascii(view, 12, 'fmt '); view.setUint32(16, 16, true); view.setUint16(20, 1, true);
  view.setUint16(22, 1, true); view.setUint32(24, RATE, true); view.setUint32(28, RATE * 2, true);
  view.setUint16(32, 2, true); view.setUint16(34, 16, true);
  ascii(view, 36, 'data'); view.setUint32(40, length, true);
  new Uint8Array(result, 44).set(pcm.subarray(0, length));
  return result;
}

function tag(view: DataView, offset: number, text: string): boolean {
  if (offset + text.length > view.byteLength) { return false; }
  for (let i = 0; i < text.length; i++) {
    if (view.getUint8(offset + i) !== text.charCodeAt(i)) { return false; }
  }
  return true;
}

export class PracticeAudio {
  private stopping: boolean = false;
  private generation: number = 0;
  private playback: audio.AudioRenderer | null = null;

  stop(): void { this.stopping = true; }

  async record(context: common.UIAbilityContext): Promise<ArrayBuffer> {
    this.stopping = false;
    const generation = ++this.generation;
    const permission: Permissions = 'ohos.permission.MICROPHONE';
    const result = await abilityAccessCtrl.createAtManager().requestPermissionsFromUser(context, [permission]);
    if (result.authResults.length === 0 || result.authResults[0] !== 0 || this.stopping || generation !== this.generation) {
      throw new Error('未获得麦克风权限');
    }
    const options: audio.AudioCapturerOptions = {
      streamInfo: { samplingRate: RATE, channels: audio.AudioChannel.CHANNEL_1,
        sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE, encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW },
      capturerInfo: { source: audio.SourceType.SOURCE_TYPE_MIC, capturerFlags: 0 }
    };
    const capturer = await audio.createAudioCapturer(options);
    const pcm = new Uint8Array(MAX_PCM);
    let length = 0;
    let started = false;
    const receive = (buffer: ArrayBuffer): void => {
      if (this.stopping || generation !== this.generation) { return; }
      const count = Math.min(buffer.byteLength, MAX_PCM - length) & ~1;
      if (count > 0) { pcm.set(new Uint8Array(buffer, 0, count), length); length += count; }
    };
    try {
      capturer.on('readData', receive);
      await capturer.start(); started = true;
      const deadline = Date.now() + 10000;
      await new Promise<void>((resolve) => {
        const timer = setInterval(() => {
          if (this.stopping || generation !== this.generation || length >= MAX_PCM || Date.now() >= deadline) {
            clearInterval(timer); resolve();
          }
        }, 50);
      });
      if (length === 0) { throw new Error('录音为空'); }
      return wav(pcm, length);
    } finally {
      capturer.off('readData', receive);
      if (started) { try { await capturer.stop(); } catch (e) {} }
      await capturer.release();
    }
  }

  async play(data: ArrayBuffer): Promise<void> {
    const view = new DataView(data);
    if (data.byteLength < 46 || data.byteLength > 320044 || !tag(view, 0, 'RIFF') || !tag(view, 8, 'WAVE') ||
      !tag(view, 12, 'fmt ') || view.getUint16(20, true) !== 1 || view.getUint16(22, true) !== 1 ||
      view.getUint32(24, true) !== RATE || view.getUint16(34, true) !== 16 || !tag(view, 36, 'data') ||
      view.getUint32(40, true) !== data.byteLength - 44 || (data.byteLength - 44) % 2 !== 0) {
      throw new Error('音频格式无效');
    }
    const options: audio.AudioRendererOptions = {
      streamInfo: { samplingRate: RATE, channels: audio.AudioChannel.CHANNEL_1,
        sampleFormat: audio.AudioSampleFormat.SAMPLE_FORMAT_S16LE, encodingType: audio.AudioEncodingType.ENCODING_TYPE_RAW },
      rendererInfo: { usage: audio.StreamUsage.STREAM_USAGE_VOICE_MESSAGE, rendererFlags: 0 }
    };
    const renderer = await audio.createAudioRenderer(options);
    this.playback = renderer;
    try {
      await renderer.start();
      let offset = 44;
      while (offset < data.byteLength && this.playback === renderer) {
        const chunk = data.slice(offset, Math.min(offset + 4096, data.byteLength));
        const written = await renderer.write(chunk);
        if (written <= 0 || written > chunk.byteLength) { throw new Error('播放失败'); }
        offset += written;
      }
      if (this.playback === renderer) { await renderer.drain(); }
    } finally {
      if (this.playback === renderer) { this.playback = null; }
      try { await renderer.stop(); } catch (e) {}
      await renderer.release();
    }
  }

  cancel(): void {
    this.stopping = true; this.generation++;
    this.playback = null;
  }
}
