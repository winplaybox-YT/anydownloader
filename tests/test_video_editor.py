import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
os.environ.setdefault("EDITOR_WORK_DIR", tempfile.mkdtemp(prefix="ed_test_"))

from starlette.testclient import TestClient

from backend.main import app
from backend import routes_editor
from backend.services.llm_router import LLMError, LLMResult, LLMRouter
from backend.services.video_editor import captions, options, pipeline, planner, render

ORIGIN = {"Origin": "https://ovd.winplaybox.in"}


def _form(**kw):
    base = {"language": "hi", "mode": "ai_mix", "caption_style": "pop", "voice": "hm_omega",
            "caption_script": "roman", "brief": "test", "channel": "Dhrusa Vlogs"}
    base.update(kw)
    return base


class TestCaptions(unittest.TestCase):
    def setUp(self):
        self.words = captions.words_from_lines([
            {"caption": "Raat ke andhere mein, ek haadsa ho gaya.", "start": 0.3, "end": 3.0},
            {"caption": "Helmet pehniye.", "start": 3.3, "end": 4.5},
        ])

    def test_words_cover_lines_in_order(self):
        self.assertEqual(len(self.words), 10)
        self.assertAlmostEqual(self.words[0]["s"], 0.3)
        self.assertAlmostEqual(self.words[7]["e"], 3.0, places=2)
        self.assertTrue(all(a["s"] <= b["s"] for a, b in zip(self.words, self.words[1:])))
        self.assertTrue(self.words[3]["brk"])  # "mein," ends a phrase

    def test_every_style_renders_events(self):
        for st in (style["id"] for style in options.CAPTION_STYLES if style["id"] != "none"):
            for width, height in ((1080, 1920), (1920, 1080)):
                ass = captions.build_ass(words=self.words, style=st, width=width, height=height, font="Inter Black",
                                         accent="#FFE500", duration=5)
                self.assertIn(f"PlayResY: {height}", ass)
                self.assertGreater(ass.count("Dialogue:"), 1, f"{st} {width}x{height}")
        none = captions.build_ass(words=self.words, style="none", width=1080, height=1920, font="Inter Black",
                                  duration=5)
        self.assertNotIn("Dialogue:", none)

    def test_caption_catalog_has_tiers_and_new_styles_support_overrides(self):
        self.assertEqual(len(options.CAPTION_STYLES), 12)
        self.assertTrue(all(style.get("tier") in ("basic", "standard", "all")
                            for style in options.CAPTION_STYLES))
        new_styles = ("neon", "bubble", "typewriter", "wordbox", "gradient", "outline")
        for style in new_styles:
            ass = captions.build_ass(words=self.words, style=style, width=1080, height=1920, font="Inter Black",
                                     accent="#FFE500", duration=5, overrides={"size": 80})
            self.assertGreater(ass.count("Dialogue:"), 1, style)
        typewriter = captions.build_ass(words=self.words, style="typewriter", width=1080, height=1920,
                                        font="Inter Black", duration=5, overrides={"size": 80})
        self.assertIn("CapBox", typewriter)

    def test_typewriter_and_wordbox_use_their_box_colors(self):
        typewriter = captions.build_ass(words=self.words, style="typewriter", width=1080, height=1920,
                                        font="Inter Black", duration=5)
        typewriter_style = next(line for line in typewriter.splitlines() if line.startswith("Style: Cap,"))
        self.assertEqual(typewriter_style.split(",")[5], captions.ass_color("#111827", 0x50))
        self.assertEqual(typewriter_style.split(",")[6], captions.ass_color("#111827", 0x50))

        wordbox = captions.build_ass(words=self.words, style="wordbox", width=1080, height=1920,
                                     font="Inter Black", duration=5)
        box_style = next(line for line in wordbox.splitlines() if line.startswith("Style: WordBox,"))
        self.assertEqual(box_style.split(",")[5], captions.ass_color("#FFE500"))
        self.assertEqual(box_style.split(",")[6], captions.ass_color("#FFE500"))
        self.assertIn(r"\1a&HFF&\3a&HFF&\4a&HFF&", wordbox)
        self.assertIn(r"\1a&HFF&\3a&H00&\4a&H00&", wordbox)
        active_text = rf"{{\c{captions.ass_color('#000000')}\bord0\shad0}}"
        restored_text = rf"{{\c{captions.ass_color('#FFFFFF')}\bord6.00\shad2.00}}"
        self.assertIn(active_text, wordbox)
        self.assertIn(restored_text, wordbox)
        self.assertLess(wordbox.index(active_text), wordbox.index(restored_text))
        self.assertIn("Dialogue: 0,", wordbox)
        self.assertIn("Dialogue: 1,", wordbox)

    def test_chunks_never_cross_phrase_break(self):
        chs = captions.chunk(captions.mark_breaks(self.words), 3)
        for ch in chs:
            self.assertFalse(any(w["brk"] for w in ch[:-1]))

    def test_text_is_escaped_and_colors_converted(self):
        self.assertEqual(captions.esc("a{\\b}c"), "abc")
        self.assertEqual(captions.ass_color("#FFE500"), "&H0000E5FF")
        self.assertEqual(captions.ass_color("bad"), "&H00FFFFFF")

    def test_hook_and_end_card(self):
        ass = captions.build_ass(words=[], style="none", width=1080, height=1920, font="Inter Black",
                                 hook={"title": "raat ka haadsa", "subtitle": ""},
                                 end_card={"title": "follow", "subtitle": "now"}, duration=30)
        self.assertIn("RAAT KA HAADSA", ass)
        self.assertIn("FOLLOW", ass)

    def test_srt(self):
        srt = captions.srt_from_words(self.words)
        self.assertTrue(srt.startswith("1\n00:00:00,300 --> "))


class TestPlanner(unittest.TestCase):
    def _prompt(self, voice_gender="", mode="ai_mix", voice_style=""):
        return planner._script_prompt(brief="", channel="", lang="hi", caption_script="roman", duration=10,
                                      frame_times=[], transcript="", mode=mode, user_script="",
                                      voice_gender=voice_gender, voice_style=voice_style)

    def test_script_prompt_uses_narrator_gender_grammar(self):
        female = self._prompt("Female")
        self.assertIn("rahi hoon", female)
        self.assertNotIn("raha hoon", female)

        male = self._prompt("Male")
        self.assertIn("raha hoon", male)
        self.assertNotIn("rahi hoon", male)

        for prompt in (self._prompt(), self._prompt("Female", mode="original")):
            self.assertNotIn("rahi hoon", prompt)
            self.assertNotIn("raha hoon", prompt)

    def test_script_prompt_uses_non_casual_narration_style(self):
        cricket = self._prompt("Female", voice_style="cricket")
        self.assertIn("Narration style: Excited live cricket-commentary energy:", cricket)
        self.assertIn("Keep every fact rule above.", cricket)
        self.assertIn("rahi hoon", cricket)
        for prompt in (self._prompt(voice_style="casual"), self._prompt(voice_style=""),
                       self._prompt(mode="original", voice_style="cricket")):
            self.assertNotIn("Narration style:", prompt)

    def test_validate_script_repairs_order_and_bounds(self):
        out = planner.validate_script({"lines": [
            {"start": 5, "tts": "b", "caption": "B"},
            {"start": 2, "tts": "c"},
            {"start": "x", "tts": ""},
            {"start": 99, "tts": "d", "caption": "D"},
        ], "hook": {"title": "x" * 99}}, duration=20, need_lines=True)
        starts = [l["start"] for l in out["lines"]]
        self.assertEqual(starts, sorted(starts))
        self.assertLessEqual(starts[-1], 19.0)
        self.assertEqual(out["lines"][1]["caption"], "c")
        self.assertEqual(len(out["hook"]["title"]), 40)

    def test_validate_script_requires_lines_for_ai_modes(self):
        with self.assertRaises(planner.PlanError):
            planner.validate_script({"lines": []}, 10, need_lines=True)
        self.assertEqual(planner.validate_script({}, 10, need_lines=False)["lines"], [])

    def test_tags_trimmed_and_deduped(self):
        tags = ",".join(f"tag number {i}" for i in range(80)) + ",Tag Number 1"
        out = planner.validate_metadata({"tags": tags, "hashtags": ["shorts", "#viral", "#viral"]}, [])
        self.assertLessEqual(len(out["tags"]), planner.TAGS_MAX)
        self.assertEqual(out["hashtags"], ["#shorts", "#viral"])

    def test_links_extracted_and_enforced(self):
        brief = "all links value is https://bit.ly/m/DhrusaVlogs. Disclaimer too"
        links = planner.extract_links(brief)
        self.assertEqual(links, ["https://bit.ly/m/DhrusaVlogs"])
        out = planner.validate_metadata({"description": "Hello"}, links)
        self.assertIn("https://bit.ly/m/DhrusaVlogs", out["description"])


class TestPlannerFallback(unittest.IsolatedAsyncioTestCase):
    async def test_plan_script_forwards_video_and_gender_to_gemini(self):
        response = {
            "summary": "A person walks.",
            "mood": "informative",
            "hook": {"title": "WATCH"},
            "end_card": {"title": "FOLLOW"},
            "lines": [{"start": 0.5, "tts": "main dekh rahi hoon", "caption": "main dekh rahi hoon"}],
        }
        with patch.object(planner.llm_router, "complete_json_vision", new_callable=AsyncMock) as complete:
            complete.return_value = response, LLMResult("", "gemini", "model", 10)
            await planner.plan_script(frames=[b"frame"], frame_times=[0.5], brief="", channel="", lang="hi",
                                      caption_script="roman", duration=10, transcript="", mode="ai_mix",
                                      voice_gender="Female", video=b"video")
        prompt = complete.await_args.args[1]
        self.assertTrue(prompt.startswith("The full video (with its audio) is attached, and frames from it in order:"))
        self.assertIn("rahi hoon", prompt)
        self.assertEqual(complete.await_args.kwargs["video"], b"video")

    async def test_unusable_provider_script_is_marked_as_fallback(self):
        with patch.object(planner.llm_router, "complete_json_vision", return_value=(
                {"lines": []}, LLMResult("", "provider", "model", 10))):
            plan = await planner.plan_script(frames=[], frame_times=[], brief="Studio lighting", channel="",
                lang="en-us", caption_script="native", duration=15, transcript="", mode="ai_mix")
        self.assertEqual(plan["llm"], "fallback:script_builder")
        self.assertEqual(plan["lines"][0]["tts"], "Studio lighting")

    async def test_short_clips_render_without_fallback_voiceover(self):
        with tempfile.TemporaryDirectory() as work_dir, patch.object(pipeline, "WORK_DIR", work_dir), \
                patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")), \
                patch.object(planner, "plan_metadata", return_value={}), \
                patch.object(pipeline.render, "probe", return_value={"duration": 2.5, "width": 480, "height": 480, "has_audio": False}), \
                patch.object(pipeline.render, "extract_frames", return_value=[]), \
                patch.object(pipeline.render, "render", return_value={"width": 480, "height": 480}) as render, \
                patch.object(pipeline.render, "measure_loudness", return_value={}), \
                patch.object(pipeline, "build_voiceover") as voiceover:
            job = pipeline.new_job(_form(format="original", accent="#FFE500"), "test")
            await pipeline._process(job, "clip.mp4")
        voiceover.assert_not_called()
        self.assertIsNone(render.call_args.kwargs["vo_path"])
        self.assertTrue(job["result"]["voiceover_skipped"])
        self.assertIn("The AI script writer was busy, so a simple script was used. The AI part of the cost is refunded.",
                      job["warnings"])
        self.assertTrue(any("Voiceover was skipped" in warning for warning in job["warnings"]))
        self.assertIn("anullsrc", pipeline.render._audio_chain("ai_replace", True, False)[0])

    async def test_all_providers_fail_and_script_fallback_returns_a_plan(self):
        with patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")):
            plan = await planner.plan_script(frames=[], frame_times=[], brief="Studio lighting", channel="",
                lang="en-us", caption_script="native", duration=15, transcript="", mode="ai_replace",
                user_script="Set the light to one side.")
        self.assertEqual(plan["llm"], "fallback:script_builder")
        self.assertIn("Set the light to one side", plan["lines"][0]["tts"])

    async def test_custom_script_fallback_does_not_add_a_spoken_cta_or_fill_short_lines(self):
        with patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")):
            for script, expected in [("Start here.\nGo!", ["Start here.", "Go!"]), ("Go", ["Go"])]:
                with self.subTest(script=script):
                    plan = await planner.plan_script(frames=[], frame_times=[], brief="Studio lighting", channel="Demo channel",
                        lang="en-us", caption_script="native", duration=15, transcript="", mode="ai_mix", user_script=script)
                    self.assertEqual([line["tts"] for line in plan["lines"]], expected)
                    self.assertEqual([line["caption"] for line in plan["lines"]], expected)

    async def test_custom_fallback_preserves_quoted_dialogue_and_wraps_overlong_sentences(self):
        quotes = ['"Go!"', "“Turn left.”"] * 30
        long_sentence = "keep walking " * 40 + "until the bridge"
        script = " ".join(quotes + [long_sentence])
        with patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")):
            plan = await planner.plan_script(frames=[], frame_times=[], brief="", channel="", lang="en-us",
                caption_script="native", duration=180, transcript="", mode="ai_mix", user_script=script)
        spoken = [line["tts"] for line in plan["lines"]]
        self.assertEqual(spoken[:len(quotes)], quotes)
        self.assertEqual(" ".join(spoken), script)

    async def test_custom_fallback_synthesizes_both_lines_of_short_clip(self):
        import numpy as np

        with patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")):
            plan = await planner.plan_script(frames=[], frame_times=[], brief="", channel="", lang="en-us",
                caption_script="native", duration=4, transcript="", mode="ai_mix", user_script="Go! Turn left.")
        with tempfile.TemporaryDirectory() as work_dir, patch.object(
                pipeline.tts, "speak", return_value=(np.zeros(pipeline.tts.SR // 2), "test")) as speak:
            voiceover = await pipeline.build_voiceover(plan["lines"], "voice", "en-us", 4,
                                                      os.path.join(work_dir, "voiceover.wav"), preserve_final_cta=False,
                                                      base_speed=1.12)
        self.assertEqual([call.args[0] for call in speak.await_args_list], ["Go!", "Turn left."])
        self.assertEqual(speak.await_args_list[0].args[3], 1.12)
        self.assertEqual([line["tts"] for line in voiceover["lines"]], ["Go!", "Turn left."])
        self.assertEqual(voiceover["dropped"], 0)

    async def test_custom_fallback_trims_only_trailing_narration_and_warns(self):
        import numpy as np

        async def speak(line, voice, lang, speed):
            seconds = 1.7 if line == "Keep walking." else 0.8
            return np.zeros(round(seconds * pipeline.tts.SR)), "test"

        with tempfile.TemporaryDirectory() as work_dir, patch.object(pipeline, "WORK_DIR", work_dir), \
                patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")), \
                patch.object(planner, "plan_metadata", return_value={}), \
                patch.object(pipeline.render, "probe", return_value={"duration": 4, "width": 480, "height": 480, "has_audio": False}), \
                patch.object(pipeline.render, "extract_frames", return_value=[]), \
                patch.object(pipeline.render, "render", return_value={"width": 480, "height": 480}), \
                patch.object(pipeline.render, "measure_loudness", return_value={}), \
                patch.object(pipeline.tts, "speak", side_effect=speak):
            job = pipeline.new_job(_form(format="original", accent="#FFE500", script="Go! Turn left. Keep walking."), "test")
            await pipeline._process(job, "clip.mp4")
        self.assertEqual([line["text"] for line in job["result"]["script"]], ["Go!", "Turn left."])
        self.assertIn("1 script line(s) were dropped to fit the video length.", job["warnings"])

    async def test_automatic_fallback_keeps_spoken_cta_when_trimming(self):
        import numpy as np

        async def speak(line, voice, lang, speed):
            seconds = {"Start walking": 2, "Turn left": 2.5, "Subscribe to Dhrusa Vlogs": 1.5}[line]
            return np.zeros(round(seconds * pipeline.tts.SR)), "test"

        with tempfile.TemporaryDirectory() as work_dir, patch.object(pipeline, "WORK_DIR", work_dir), \
                patch.object(planner.llm_router, "complete_json_vision", side_effect=LLMError("all providers failed")), \
                patch.object(planner, "plan_metadata", return_value={}), \
                patch.object(pipeline.render, "probe", return_value={"duration": 7, "width": 480, "height": 480, "has_audio": False}), \
                patch.object(pipeline.render, "extract_frames", return_value=[]), \
                patch.object(pipeline.render, "render", return_value={"width": 480, "height": 480}), \
                patch.object(pipeline.render, "measure_loudness", return_value={}), \
                patch.object(pipeline.tts, "speak", side_effect=speak):
            job = pipeline.new_job(_form(format="original", accent="#FFE500", brief="Start walking. Turn left."), "test")
            await pipeline._process(job, "clip.mp4")
        self.assertEqual([line["text"] for line in job["result"]["script"]], ["Start walking", "Subscribe to Dhrusa Vlogs"])
        self.assertIn("1 script line(s) were dropped to fit the video length.", job["warnings"])

    async def test_all_providers_fail_and_metadata_fallback_returns_a_plan(self):
        with patch.object(planner.llm_router, "complete_json", side_effect=LLMError("all providers failed")):
            plan = await planner.plan_metadata(brief="Studio lighting", channel="", lang="en-us",
                summary="", script_text="", duration=15)
        self.assertEqual(plan["llm"], "fallback:metadata_builder")
        self.assertEqual(plan["titles"][0], "Studio lighting #shorts")

class TestOptions(unittest.TestCase):
    def test_every_language_has_a_voice(self):
        for lang in options.LANGUAGES:
            self.assertTrue(options.voices_for(lang["id"]), lang["id"])

    def test_voice_language_check(self):
        self.assertTrue(options.voice_ok_for("hm_omega", "hi"))
        self.assertFalse(options.voice_ok_for("hm_omega", "ta"))
        self.assertTrue(options.voice_ok_for("af_heart", "en-in"))

    def test_voice_style_catalog(self):
        self.assertEqual(len(options.VOICE_STYLES), 8)
        self.assertEqual(set(options.VOICE_STYLE_BY_ID), {
            "casual", "witty", "documentary", "cricket", "shayari", "villain", "western", "hype"})
        self.assertTrue(all(style.get("tier") in ("basic", "standard", "all") and style.get("prompt")
                            for style in options.VOICE_STYLES))


class TestAudioProcessing(unittest.TestCase):
    def test_cleanup_filter_is_limited_to_original_audio(self):
        for mode, has_orig, has_vo, expected in (
                ("ai_mix", True, True, True), ("original", True, False, True),
                ("ai_replace", True, True, False)):
            graph, _ = render._audio_chain(mode, has_orig, has_vo, cleanup=True)
            if expected:
                self.assertIn("highpass=f=80", graph)
                self.assertIn("lowpass=f=12000", graph)
                self.assertIn("afftdn=nr=12:nf=-30:tn=1", graph)
            else:
                self.assertNotIn("afftdn", graph)


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for silence-cut tests")
class TestSilenceCut(unittest.TestCase):
    def _clip(self, path, with_silence, silent=False):
        ffmpeg = shutil.which("ffmpeg")
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
               "color=c=black:s=320x240:r=25:d=4"]
        if silent:
            cmd += ["-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=4",
                    "-map", "0:v:0", "-map", "1:a:0"]
        elif with_silence:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
                    "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2",
                    "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
                    "-filter_complex", "[1:a][2:a][3:a]concat=n=3:v=0:a=1[a]",
                    "-map", "0:v:0", "-map", "[a]"]
        else:
            cmd += ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=4",
                    "-map", "0:v:0", "-map", "1:a:0"]
        cmd += ["-t", "4", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _late_audio_clip(self, path):
        ffmpeg = shutil.which("ffmpeg")
        audio_path = path + ".wav"
        subprocess.run([
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
            "-f", "lavfi", "-i", "anullsrc=r=44100:cl=mono:d=2",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=1",
            "-filter_complex", "[0:a][1:a][2:a]concat=n=3:v=0:a=1[a]",
            "-map", "[a]", "-c:a", "pcm_s16le", audio_path,
        ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        subprocess.run([
            ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
            "color=c=black:s=320x240:r=25:d=4", "-itsoffset", "0.5", "-i", audio_path,
            "-map", "0:v:0", "-map", "1:a:0", "-t", "4",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path,
        ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _multi_pause_clip(self, path):
        ffmpeg = shutil.which("ffmpeg")
        cmd = [ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i",
               "color=c=black:s=320x240:r=25:d=11"]
        audio_inputs = []
        for index in range(9):
            duration = 1.5 if index % 2 else 1
            source = (f"anullsrc=r=48000:cl=mono:d={duration}" if index % 2
                      else f"sine=frequency=440:sample_rate=48000:duration={duration}")
            cmd += ["-f", "lavfi", "-i", source]
            audio_inputs.append(f"[{index + 1}:a]")
        cmd += ["-filter_complex", f"{''.join(audio_inputs)}concat=n=9:v=0:a=1[a]",
                "-map", "0:v:0", "-map", "[a]", "-t", "11",
                "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path]
        subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _speech_light_clip(self, path):
        ffmpeg = shutil.which("ffmpeg")
        subprocess.run([
            ffmpeg, "-v", "error", "-y",
            "-f", "lavfi", "-i", "color=c=black:s=320x240:r=25:d=12",
            "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=1.5",
            "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=10.5",
            "-filter_complex", "[1:a][2:a]concat=n=2:v=0:a=1[a]",
            "-map", "0:v:0", "-map", "[a]", "-t", "12",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", path,
        ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def _streams(self, path):
        ffprobe = shutil.which("ffprobe")
        result = subprocess.run([
            ffprobe, "-v", "error", "-show_entries", "stream=codec_type,start_time,duration",
            "-of", "json", path,
        ], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        return {
            stream["codec_type"]: {
                key: float(stream[key]) for key in ("start_time", "duration") if key in stream
            }
            for stream in json.loads(result.stdout)["streams"]
        }

    def test_cuts_long_silence_and_keeps_short_or_no_audio_unchanged(self):
        with tempfile.TemporaryDirectory() as work_dir:
            source = os.path.join(work_dir, "pauses.mp4")
            cut = os.path.join(work_dir, "cut.mp4")
            self._clip(source, True)
            self.assertEqual(render.probe(source)["has_audio"], True)
            with patch.object(render, "run", wraps=render.run) as run:
                cut_path = render.cut_silence(source, cut, render.probe(source))
            graph_call = next(call for call in run.call_args_list if "-filter_complex" in call.args[0])
            graph_args = graph_call.args[0]
            graph = graph_args[graph_args.index("-filter_complex") + 1]
            self.assertNotIn("split", graph)
            self.assertNotIn("concat", graph)
            self.assertIn("fps=30,select=", graph)
            self.assertIn(r"gte(t\,", graph)
            self.assertIn(r"*lt(t\,", graph)
            self.assertIn("aresample=48000:async=1:first_pts=0,asetnsamples=n=1600:p=1,aselect=", graph)
            self.assertEqual(cut_path, cut)
            self.assertAlmostEqual(render.probe(cut)["duration"], 2.3, delta=0.4)

            clean = os.path.join(work_dir, "clean.mp4")
            self._clip(clean, False)
            self.assertIsNone(render.cut_silence(clean, os.path.join(work_dir, "clean-cut.mp4"),
                                                 render.probe(clean)))
            self.assertIsNone(render.cut_silence(source, cut, {
                "duration": 4, "has_audio": False, "width": 320, "height": 240}))

            silent = os.path.join(work_dir, "silent.mp4")
            self._clip(silent, False, silent=True)
            self.assertTrue(render.probe(silent)["has_audio"])
            self.assertIsNone(render.cut_silence(silent, os.path.join(work_dir, "silent-cut.mp4"),
                                                 render.probe(silent)))

    def test_late_audio_stays_in_sync_after_silence_cut(self):
        with tempfile.TemporaryDirectory() as work_dir:
            source = os.path.join(work_dir, "late-audio.mp4")
            cut = os.path.join(work_dir, "late-audio-cut.mp4")
            self._late_audio_clip(source)
            original_streams = self._streams(source)
            self.assertAlmostEqual(original_streams["audio"]["start_time"]
                                   - original_streams["video"]["start_time"], 0.5, delta=0.05)

            self.assertEqual(render.cut_silence(source, cut, render.probe(source)), cut)
            streams = self._streams(cut)
            self.assertLess(abs(streams["audio"]["start_time"] - streams["video"]["start_time"]), 0.05)
            self.assertLess(abs(streams["audio"]["duration"] - streams["video"]["duration"]), 0.15)

    def test_multiple_pause_audio_and_video_durations_stay_aligned(self):
        with tempfile.TemporaryDirectory() as work_dir:
            source = os.path.join(work_dir, "multiple-pauses.mp4")
            cut = os.path.join(work_dir, "multiple-pauses-cut.mp4")
            self._multi_pause_clip(source)

            self.assertEqual(render.cut_silence(source, cut, render.probe(source)), cut)
            streams = self._streams(cut)
            self.assertLess(abs(streams["audio"]["duration"] - streams["video"]["duration"]), 0.05)

    def test_keeps_speech_light_clip_with_short_remainder(self):
        with tempfile.TemporaryDirectory() as work_dir:
            source = os.path.join(work_dir, "speech-light.mp4")
            cut = os.path.join(work_dir, "speech-light-cut.mp4")
            self._speech_light_clip(source)

            self.assertEqual(render.cut_silence(source, cut, render.probe(source)), cut)
            self.assertAlmostEqual(render.probe(cut)["duration"], 1.8, delta=0.2)


class _GeminiResponse:
    def __init__(self, text):
        self.text = text

    def raise_for_status(self):
        pass

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": self.text}]}}]}


class TestGeminiVideo(unittest.IsolatedAsyncioTestCase):
    async def test_vision_uses_video_before_frames(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "LLM_PROVIDER_ORDER": "gemini"}):
            router = LLMRouter()
            client = router.client
            post = AsyncMock(return_value=_GeminiResponse('{"ok": true}'))
            with patch.object(client, "post", post):
                result, provider = await router.complete_json_vision(
                    "system", "user", [b"frame-1", b"frame-2"], video=b"video")
            parts = post.await_args.kwargs["json"]["contents"][0]["parts"]
            self.assertEqual(result, {"ok": True})
            self.assertEqual(provider.provider, "gemini")
            self.assertEqual(post.await_count, 1)
            self.assertEqual([part["inline_data"]["mime_type"] for part in parts[:-1]],
                             ["video/mp4", "image/jpeg", "image/jpeg"])
            self.assertEqual(base64.b64decode(parts[0]["inline_data"]["data"]), b"video")
            self.assertEqual(base64.b64decode(parts[1]["inline_data"]["data"]), b"frame-1")
            self.assertEqual(base64.b64decode(parts[2]["inline_data"]["data"]), b"frame-2")
            self.assertEqual(parts[-1], {"text": "user"})
            await client.aclose()

    async def test_frame_retry_after_video_failure_counts_no_breaker_failure(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "LLM_PROVIDER_ORDER": "gemini"}):
            router = LLMRouter()
            client = router.client
            post = AsyncMock(side_effect=[RuntimeError("video failed"), _GeminiResponse('{"ok": true}')])
            with patch.object(client, "post", post):
                result, provider = await router.complete_json_vision(
                    "system", "user", [b"frame-1", b"frame-2"], video=b"video")
            frame_parts = post.await_args_list[1].kwargs["json"]["contents"][0]["parts"]
            self.assertEqual(result, {"ok": True})
            self.assertEqual(provider.provider, "gemini")
            self.assertEqual(post.await_count, 2)
            self.assertEqual([part["inline_data"]["mime_type"] for part in frame_parts[:-1]],
                             ["image/jpeg", "image/jpeg"])
            self.assertTrue(frame_parts[-1]["text"].endswith(
                "(Note: the full video could not be attached; use only the frames, which are attached.)"))
            self.assertEqual(router.breaker.fails.get("gemini", 0), 0)
            self.assertNotIn("gemini", router.breaker.open_until)
            await client.aclose()

    async def test_frames_without_video_keep_the_original_text(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "test-key", "LLM_PROVIDER_ORDER": "gemini"}):
            router = LLMRouter()
            client = router.client
            post = AsyncMock(return_value=_GeminiResponse('{"ok": true}'))
            with patch.object(client, "post", post):
                await router.complete_json_vision("system", "user", [b"frame"])
            parts = post.await_args.kwargs["json"]["contents"][0]["parts"]
            self.assertEqual(parts[-1], {"text": "user"})
            await client.aclose()


@unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg is required for analysis proxy tests")
class TestAnalysisProxy(unittest.TestCase):
    def test_builds_360_pixel_short_side_proxy_with_audio(self):
        with tempfile.TemporaryDirectory() as work_dir:
            source = os.path.join(work_dir, "source.mp4")
            proxy = os.path.join(work_dir, "analysis.mp4")
            subprocess.run([shutil.which("ffmpeg"), "-v", "error", "-y", "-f", "lavfi", "-i",
                            "testsrc=d=2:s=640x360", "-f", "lavfi", "-i", "sine=d=2", "-shortest",
                            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", source], check=True,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual(render.make_analysis_proxy(source, proxy, 2), proxy)
            info = render.probe(proxy)
            self.assertEqual(min(info["width"], info["height"]), 360)
            self.assertTrue(info["has_audio"])

    def test_missing_input_returns_none(self):
        with tempfile.TemporaryDirectory() as work_dir:
            self.assertIsNone(render.make_analysis_proxy(os.path.join(work_dir, "missing.mp4"),
                                                         os.path.join(work_dir, "analysis.mp4"), 2))


class TestEditorRoutes(unittest.TestCase):
    def setUp(self):
        wd = patch.object(pipeline, "WORK_DIR", tempfile.mkdtemp(prefix="ed_test_"))
        wd.start()
        self.addCleanup(wd.stop)
        self.client = TestClient(app, base_url="https://api.winplaybox.in", headers=ORIGIN)
        self.ip = f"10.9.{os.getpid() % 250}.{id(self) % 250}"

    def _post(self, data=None, files=True, ip=None):
        f = {"file": ("clip.mp4", b"\x00" * 2048, "video/mp4")} if files else None
        headers = {"X-Forwarded-For": ip or self.ip}
        if files and "wpb_guest" not in self.client.cookies:
            self.client.get("/api/auth/session", headers=headers)
        return self.client.post("/api/editor/jobs", data=data or _form(), files=f, headers=headers)

    def test_options(self):
        r = self.client.get("/api/editor/options")
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertTrue(body["voices"])
        self.assertEqual(len(body["voice_styles"]), 8)
        self.assertEqual(body["quota"]["limit"], routes_editor.DAILY_LIMIT)

    def test_requires_site_origin(self):
        r = TestClient(app).get("/api/editor/options")
        self.assertEqual(r.status_code, 403)

    def test_validation_errors(self):
        with patch.object(routes_editor, "rate_limit", return_value=(True, 9)):
            self.assertEqual(self._post(files=False).status_code, 400)
            self.assertEqual(self._post(_form(language="xx")).status_code, 400)
            self.assertEqual(self._post(_form(voice="ta-IN-PallaviNeural")).status_code, 400)
            self.assertEqual(self._post(_form(voice_style="unknown")).status_code, 400)
        self.assertEqual(routes_editor._settings_from_form(_form(voice_style="unknown"))[1],
                         "Unsupported voice style.")
        r = self.client.post("/api/editor/jobs", json={"a": 1})
        self.assertEqual(r.status_code, 400)

    def test_voice_style_defaults_and_original_mode_disables_it(self):
        settings, error = routes_editor._settings_from_form(_form())
        self.assertFalse(error)
        self.assertEqual(settings["voice_style"], "casual")
        settings, error = routes_editor._settings_from_form(_form(mode="original", voice_style="hype"))
        self.assertFalse(error)
        self.assertIsNone(settings["voice_style"])
        settings, error = routes_editor._settings_from_form(
            _form(audio_cleanup="1", silence_cut="1"))
        self.assertFalse(error)
        self.assertTrue(settings["audio_cleanup"] and settings["silence_cut"])
        settings, error = routes_editor._settings_from_form(_form())
        self.assertFalse(error)
        self.assertFalse(settings["audio_cleanup"] or settings["silence_cut"])

    @patch.object(routes_editor.pipeline, "start")
    def test_credits_debit_once_and_refund_on_failure(self, start):
        cheap = _form(mode="original", caption_style="pop", brief="", overlays="0")
        gid = self.client.get("/api/auth/session").json()["identity"]["guest_id"]
        self.client.headers["x-guest-id"] = gid
        if True:
            r1 = self._post(cheap)
            self.assertEqual(r1.status_code, 202, r1.text)
            job1 = r1.json()["job"]
            # one active job at a time per client
            self.assertEqual(self._post(cheap).status_code, 409)
            before = self.client.get("/api/auth/session").json()["identity"]["credits"]
            # a failed job gives the credit back exactly once
            on_finish = start.call_args_list[0].args[2]
            import asyncio
            asyncio.run(on_finish({"id": job1["id"], "status": "failed"}))
            asyncio.run(on_finish({"id": job1["id"], "status": "failed"}))
            after = self.client.get("/api/auth/session").json()["identity"]["credits"]
            self.assertEqual(after - before, r1.json()["quote"]["total_cost"])

    def test_insufficient_credits_is_402(self):
        expensive = _form(resolution="2160")
        r = self._post(expensive)
        self.assertIn(r.status_code, (402, 403))

    def test_health(self):
        r = self.client.get("/api/editor/health")
        self.assertEqual(r.status_code, 200)
        self.assertIn("ffmpeg", r.json())
        self.assertTrue(r.json()["ok"])
        self.assertIn("Inter-Black.otf", r.json()["fonts"])

    def test_warmup_needs_admin(self):
        self.assertEqual(self.client.post("/api/editor/warmup").status_code, 401)

    def test_job_status_and_files_404(self):
        self.assertEqual(self.client.get("/api/editor/jobs/not-a-uuid").status_code, 404)
        r = TestClient(app).get("/api/editor/jobs/00000000-0000-0000-0000-000000000000/file/video")
        self.assertEqual(r.status_code, 404)


if __name__ == "__main__":
    unittest.main()
