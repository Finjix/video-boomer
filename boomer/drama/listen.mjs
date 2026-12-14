// Import from the Codex Node REPL. Audio goes straight into the current conversation.
import { existsSync } from "node:fs";
import { mkdir, readFile, rename, writeFile } from "node:fs/promises";
import { createHash } from "node:crypto";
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
  const seen = new Map();
  const digest = bytes => createHash("sha256").update(bytes).digest("hex");
  const records = path("review", "references.json");

  async function play(file, start, end) {
    if (!file) return repl.write("无音轨");
    const wav = await readFile(file);
    const sound = start === undefined ? wav : excerpt(wav, start, end);
    await repl.emitAudio("data:audio/wav;base64," + sound.toString("base64"));
  }

  return {
    // Show original images, not just the small tiles in the overview. Record only bytes actually shown.
    async references(...files) {
      if (!files.length) {
        const script = await read(path("script.json"));
        files = [
          ...(script.locations ?? []).flatMap(l => ["plates/" + l.id + ".png", "masters/" + l.id + ".png"]),
          ...script.shots.map(s => "keyframes/" + s.id + ".png"),
          "cover.png",
        ].filter(file => existsSync(path(file)));
      }
      if (!files.length) throw new Error("未找到参考图，请先生成图片");
      for (const file of files) {
        const bytes = await readFile(path(file));
        repl.write(file + " · 人和物看起来协调吗？表情、姿态和遮挡自然吗？允许适度夸张。");
        await repl.emitImage(bytes);
        seen.set(file, digest(bytes));
      }
    },

    async noteReferences(observations) {
      const notes = existsSync(records) ? await read(records) : {};
      for (const [file, note] of Object.entries(observations)) {
        if (note === false) {
          delete notes[file];
          continue;
        }
        if (typeof note !== "string" || !note.trim()) throw new Error(file + " 请写明实际观察到的比例依据");
        const sha256 = seen.get(file);
        if (!sha256 || sha256 !== digest(await readFile(path(file)))) {
          throw new Error(file + " 未看过或已换图，请用 film.references 重新检查");
        }
        notes[file] = { sha256, note: note.trim() };
      }
      await mkdir(path("review"), { recursive: true });
      await writeFile(records + ".tmp", JSON.stringify(notes, null, 2));
      await rename(records + ".tmp", records);
    },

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
