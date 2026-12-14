// Import from the Codex Node REPL. Audio goes straight into the current conversation.
import { existsSync } from "node:fs";
import { readFile, rename, writeFile } from "node:fs/promises";
import { join } from "node:path";
import { Buffer } from "node:buffer";

// Slice the 24 kHz mono PCM proxies in memory. FFmpeg may include metadata before the data chunk.
function excerpt(wav, start, end) {
  let i = 12;
  while (i + 8 <= wav.length && wav.toString("ascii", i, i + 4) !== "data") {
    const size = wav.readUInt32LE(i + 4);
    i += 8 + size + (size & 1);
  }
  if (i + 8 > wav.length) throw new Error("WAV 缺少音频数据");
  const header = i + 8;
  const offset = t => header + Math.round(t * 24000) * 2;
  if (!(0 <= start && start < end && offset(start) < wav.length)) throw new Error("回听时间超出片段范围");
  const out = Buffer.concat([wav.subarray(0, header), wav.subarray(offset(start), offset(end))]);
  out.writeUInt32LE(out.length - 8, 4);
  out.writeUInt32LE(out.length - header, i + 4);
  return out;
}

export function openReview(repl, project) {
  const path = (...parts) => join(project, ...parts);
  const read = async file => JSON.parse((await readFile(file, "utf8")).replace(/^\uFEFF/, ""));
  const qa = id => path("clips", id + ".qa.json");
  const heard = new Map();

  async function play(file, start, end) {
    if (!file) return repl.write("无音轨");
    const wav = await readFile(file);
    const sound = start === undefined ? wav : excerpt(wav, start, end);
    await repl.emitAudio("data:audio/wav;base64," + sound.toString("base64"));
  }

  return {
    async sample() {
      const file = path("analysis", "sample_audio.wav");
      return play(existsSync(file) ? file : null);
    },

    // Listen across a cut in the actual mix, or focus on a syllable in the source take.
    async range(start, end, source = "final") {
      const file = source === "final" ? path("review", "final_audio", "mix.wav")
        : source === "sample" ? path("analysis", "sample_audio.wav")
        : path("clips", source + ".audio.wav");
      return play(existsSync(file) ? file : null, start, end);
    },

    async clips(...ids) {
      if (!ids.length) ids = (await read(path("script.json"))).shots.map(s => s.id);
      for (const id of ids) {
        const take = await read(qa(id));
        repl.write(id + " · " + take.clip_seconds + "s");
        await play(take.audio && path(take.audio));
        await repl.emitImage(await readFile(path(take.sheet)));
        const lines = take.lines ?? take.draft_lines;
        if (lines?.length) repl.write({ [take.lines ? "实听校正" : "脚本时间草稿"]: lines });
        heard.set(id, take.source);
      }
    },

    // Record only the listener's explicit observations. Leave draft timings alone unless given new lines.
    async note(observations) {
      for (const [id, note] of Object.entries(observations)) {
        const file = qa(id);
        const take = await read(file);
        if (heard.has(id) && heard.get(id) !== take.source) {
          throw new Error(id + " 已换片，请听新片段后再记录");
        }
        const update = typeof note === "boolean" ? { matches_script: note } : note;
        for (const key of ["matches_script", "lines", "audio_issues"]) {
          if (key in update) take[key] = update[key];
        }
        await writeFile(file + ".note", JSON.stringify(take, null, 2));
        await rename(file + ".note", file);
      }
    },

    async final(...ids) {
      const { audio } = await read(path("review", "final_review.json"));
      if (!ids.length) return play(audio.mix);
      for (const id of ids) {
        const shot = audio.shots.find(s => s.id === id);
        if (!shot) throw new Error("找不到成片音频 " + id);
        repl.write(id + " · " + shot.start + "–" + shot.end + "s");
        await play(shot.audio);
      }
    },
  };
}
