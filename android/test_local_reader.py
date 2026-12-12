"""Run with python -m unittest android.test_local_reader. No device or saved credentials required."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from zipfile import ZIP_DEFLATED, ZipFile

from android.app.src.main.python import local_reader as reader


class LocalReaderTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.folder = Path(root.name)
        self.archive = self.folder / "article.zip"

    def test_document_order_posters_and_lazy_media(self):
        plain = b"media sample" * 31000
        with ZipFile(self.archive, "w") as z:
            z.writestr("index.html", """<header>title</header><main><h2>第一段</h2>
                <script>远程脚本</script><p>正文<strong>加粗</strong></p>
                <img src="./article-assets/foo.jpg"><video controls src="movie.mp4" poster="article-assets/foo.jpg">
                视频</video><audio src="song.mp3" controls>声音</audio>
                <p><img src="https://example.org/no.jpg"></p><img src="../outside.jpg">
                <aside>音频未保存</aside></main>""")
            z.writestr("article-assets/foo.jpg", b"media")
            z.writestr("movie.mp4", plain)
            z.writestr("song.mp3", b"wave")
            z.writestr("../outside.jpg", b"rejected")
        with self.archive.open("rb") as f:
            book = json.loads(reader.catalog(f.fileno()))
            self.assertTrue(book["article"])
            blocks = book["rows"]
            self.assertEqual([r["kind"] for r in blocks],
                             ["heading", "text", "image", "video", "audio", "text", "text", "text"])
            self.assertEqual(blocks[1]["text"], "正文加粗")
            self.assertEqual(blocks[3]["poster"], blocks[2])
            self.assertEqual(blocks[7]["text"], "音频未保存")
            self.assertEqual(list(self.folder.iterdir()), [self.archive])
            target = self.folder / "active.mp4"
            reader.materialize(f.fileno(), blocks[3]["id"], len(plain), target, SimpleNamespace(cancelled=lambda: False))
            self.assertEqual(hashlib.sha256(target.read_bytes()).digest(), hashlib.sha256(plain).digest())
            self.assertFalse(f.closed)

    def test_mixed_album_and_interrupted_read(self):
        with ZipFile(self.archive, "w") as z:
            z.writestr("01.jpg", b"image")
            z.writestr("01_clean.png", b"clean")
            z.writestr("01.mov", b"m" * 524288)
            z.writestr("sound.aac", b"a")
            z.writestr("metadata.json", "{}")
            z.writestr("/absolute.png", "no")
        with self.archive.open("rb") as f:
            book = json.loads(reader.catalog(f.fileno()))
            self.assertFalse(book["article"])
            self.assertEqual([r["kind"] for r in book["rows"]], ["image", "image", "video", "audio"])
            target = self.folder / "one.mov"
            waiting = iter([False, True])
            with self.assertRaises(InterruptedError):
                reader.materialize(f.fileno(), 2, 524288, target, SimpleNamespace(cancelled=lambda: next(waiting)))
            self.assertFalse(target.exists())
            with self.assertRaises(ValueError):
                reader.materialize(f.fileno(), 2, 20, target, SimpleNamespace(cancelled=lambda: False))
            self.assertFalse(target.exists())

    def test_too_large_index(self):
        with ZipFile(self.archive, "w") as z:
            z.writestr("index.html", b"x" * (reader._MAX_TEXT + 1))
        with self.archive.open("rb") as f:
            with self.assertRaises(ValueError):
                reader.catalog(f.fileno())

    def test_archive_slice_is_bounded_and_media_keeps_its_original_order(self):
        media = bytes(range(256)) * 4096
        with ZipFile(self.archive, "w") as z:
            z.writestr("index.html", """<html><body><header>忽略此处</header>
                <article><p>开头</p><video poster="封面.jpg"><source src="https://example.org/f.mp4">
                <source src="./视频%20流.mp4?t=2#first"></video>
                <audio><source src="声音.m4a"></audio><p>结尾</p></article></body></html>""")
            z.writestr("封面.jpg", b"cover")
            z.writestr("声音.m4a", b"audio", compress_type=ZIP_DEFLATED)
            with z.open("视频 流.mp4", "w", force_zip64=True) as out:
                out.write(media)
            z.writestr("附录.mp3", b"another file")
        with self.archive.open("rb") as f:
            rows = json.loads(reader.catalog(f.fileno()))["rows"]
            self.assertEqual([r["kind"] for r in rows], ["text", "video", "audio", "text", "heading", "audio"])
            self.assertEqual(rows[1]["poster"]["name"], "封面.jpg")
            self.assertNotIn("offset", rows[2])
            self.assertEqual(rows[-1]["name"], "附录.mp3")
            for row, content in ((rows[1], media), (rows[-1], b"another file")):
                f.seek(row["offset"])
                self.assertEqual(f.read(row["size"]), content)
            exact = self.folder / "audio.m4a"
            reader.materialize(f.fileno(), rows[2]["id"], rows[2]["size"], exact,
                               SimpleNamespace(cancelled=lambda: False))
            self.assertEqual(exact.read_bytes(), b"audio")

    def test_mime_mismatch_does_not_render_audio_as_video(self):
        with ZipFile(self.archive, "w") as z:
            z.writestr("index.html", '<main><video src="voice.m4a"></video><p>正文</p></main>')
            z.writestr("voice.m4a", b"sample")
        with self.archive.open("rb") as f:
            rows = json.loads(reader.catalog(f.fileno()))["rows"]
            self.assertEqual(rows[0]["kind"], "text")
            self.assertNotIn("video", [row["kind"] for row in rows])
            self.assertEqual(rows[-1]["kind"], "audio")

    def test_real_mp4_with_audio(self):
        from imageio_ffmpeg import get_ffmpeg_exe
        ffmpeg = get_ffmpeg_exe()
        sample = self.folder / "av.mp4"
        subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:d=2:r=24",
                        "-f", "lavfi", "-i", "sine=frequency=440:duration=2", "-c:v", "libx264", "-c:a", "aac",
                        str(sample)], check=True, timeout=30)
        with ZipFile(self.archive, "w") as z:
            z.writestr("index.html", '<main><p>正文</p><video src="article-assets/video-001.mp4"></video></main>')
            with z.open("article-assets/video-001.mp4", "w", force_zip64=True) as out:
                out.write(sample.read_bytes())
        with self.archive.open("rb") as f:
            row = json.loads(reader.catalog(f.fileno()))["rows"][1]
            f.seek(row["offset"])
            self.assertEqual(f.read(row["size"]), sample.read_bytes())
            target = self.folder / "read.mp4"
            reader.materialize(f.fileno(), row["id"], row["size"], target, SimpleNamespace(cancelled=lambda: False))
            self.assertEqual(sample.read_bytes(), target.read_bytes())
            subprocess.run([ffmpeg, "-v", "error", "-xerror", "-i", str(target), "-map", "0:v:0", "-map", "0:a:0",
                            "-f", "null", "-"], check=True, timeout=30)


if __name__ == "__main__":
    unittest.main()
