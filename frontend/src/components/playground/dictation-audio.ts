// Browser recorders commonly produce WebM or MP4. Some transcription
// providers only accept WAV, MP3, FLAC or Ogg.
export async function transcriptionAudio(file: File, limit: number) {
  if (
    !/\.(webm|mp4|m4a)$/i.test(file.name) ||
    file.size > limit ||
    typeof OfflineAudioContext === "undefined"
  )
    return file;
  const rate = 16000;
  const context = new OfflineAudioContext(1, 1, rate);
  const audio = await context
    .decodeAudioData(await file.arrayBuffer())
    .catch(() => null);
  // Preserve native uploads when the browser lacks a decoder or PCM would
  // exceed the gateway limit.
  if (!audio || !audio.length || 44 + audio.length * 2 > limit) return file;
  const pcm = new ArrayBuffer(44 + audio.length * 2);
  const view = new DataView(pcm);
  view.setUint32(0, 0x52494646); // RIFF
  view.setUint32(4, pcm.byteLength - 8, true);
  view.setUint32(8, 0x57415645); // WAVE
  view.setUint32(12, 0x666d7420); // fmt
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true); // PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  view.setUint32(36, 0x64617461); // data
  view.setUint32(40, pcm.byteLength - 44, true);
  const channels = Array.from({ length: audio.numberOfChannels }, (_, i) =>
    audio.getChannelData(i),
  );
  for (let i = 0; i < audio.length; i++) {
    let sum = 0;
    for (const channel of channels) sum += channel[i];
    const sample = Math.max(-1, Math.min(1, sum / channels.length));
    view.setInt16(44 + i * 2, Math.round(sample * 32767), true);
  }
  return new File([pcm], "recording.wav", { type: "audio/wav" });
}
