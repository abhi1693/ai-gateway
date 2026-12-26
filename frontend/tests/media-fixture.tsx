import { useState } from "react";
import { createRoot } from "react-dom/client";
import { Files } from "@/features/media/files";
import { artifacts } from "@/features/media/result";

// A second of silence lets the browser resolve a real duration without a provider.
function recording() {
  const wave = new Uint8Array(8044);
  const header = new DataView(wave.buffer);
  const text = new TextEncoder();
  wave.set(text.encode("RIFF"));
  header.setUint32(4, wave.length - 8, true);
  wave.set(text.encode("WAVEfmt "), 8);
  header.setUint32(16, 16, true);
  header.setUint16(20, 1, true);
  header.setUint16(22, 1, true);
  header.setUint32(24, 8000, true);
  header.setUint32(28, 8000, true);
  header.setUint16(32, 1, true);
  header.setUint16(34, 8, true);
  wave.set(text.encode("data"), 36);
  header.setUint32(40, wave.length - 44, true);
  wave.fill(128, 44);
  return btoa(String.fromCodePoint(...wave));
}

const data = recording();
const audio = artifacts("voice", {
  audio: { format: "wav", data, transcript: "Research & <test>" },
});
const other = artifacts("other", {
  audio: { format: "wav", data },
});
const movie = artifacts("video", {
  videos: [
    { type: "video_url", video_url: { url: "data:video/mp4;base64,AAAA" } },
  ],
});
const images = artifacts("photos", {
  images: ["iVBORw0KGgo", "iVBORw0KGgoA"].map((raw) => ({
    type: "image_url",
    image_url: { url: "data:image/png;base64," + raw },
  })),
});

function Fixture() {
  const [items, setItems] = useState([...audio, ...movie]);
  const [edit, setEdit] = useState("");
  return (
    <>
      <button onClick={() => setItems([...movie, ...audio])}>Reverse</button>
      <button onClick={() => setItems(other)}>Another result</button>
      <Files items={items} />
      <Files items={images} onEdit={(item) => setEdit(item.filename)} />
      <output>{edit}</output>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<Fixture />);
