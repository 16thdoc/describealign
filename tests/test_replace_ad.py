import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import describealign as da

CLIP = Path(__file__).resolve().parents[1]/'test_media'/'ask_dad_trimmed.mp4'


class ReplaceADTests(unittest.TestCase):
  def test_reference_uses_audio_ordinal_and_preserves_global_indices(self):
    for tag in ({'tags': {'title': 'Audio Description'}},
                {'tags': {'handler_name': 'Audio Description'}},
                {'disposition': {'visual_impaired': 1}},
                {'disposition': {'descriptions': 1}}):
      with self.subTest(tag=tag):
        streams = [{'codec_type': 'video', 'index': 0},
                   dict(tag, codec_type='audio', index=1),
                   {'codec_type': 'subtitle', 'index': 2},
                   {'codec_type': 'audio', 'index': 3, 'tags': {'language': 'ita'}},
                   {'codec_type': 'audio', 'index': 4, 'tags': {'language': 'eng'}}]
        kept, reference, old = da.plan_ad_replacement({'streams': streams})
        self.assertEqual([s['index'] for s in kept['streams']], [0, 2, 3, 4])
        self.assertEqual((reference, old), (2, 1))
        self.assertEqual(len(streams), 5)

  def test_no_missing_or_ambiguous_replacement(self):
    video = {'codec_type': 'video', 'index': 0}
    ad = {'codec_type': 'audio', 'tags': {'title': 'Audio Description'}, 'index': 1}
    main = {'codec_type': 'audio', 'index': 2}
    for streams in ([video, main], [video, ad], [video, main, ad, ad], [main, ad]):
      with self.assertRaises(ValueError):
        da.plan_ad_replacement({'streams': streams})
    with self.assertRaisesRegex(ValueError, 'validation_manifest'):
      da.combine(str(CLIP), str(CLIP), stretch_audio=True, replace_ad=True)

  def test_real_replacement_retains_other_streams_and_checks_the_new_track(self):
    def run(*args):
      return subprocess.check_output([da.get_ffmpeg(), '-nostdin', '-v', 'error', *map(str, args)])
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      video, track, manifest = base/'control.AD.mkv', base/'new.wav', base/'validation.json'
      # Real existing media, old description first, two ordinary tracks and a subtitle.
      subs = base/'captions.srt'
      subs.write_text('1\n00:00:02,000 --> 00:00:03,000\nCaption\n\n', encoding='ascii')
      run('-i', CLIP, '-i', subs, '-map', '0:v:0', '-map', '0:a:0', '-map', '0:a:0',
          '-map', '0:a:0', '-map', '1:s', '-c', 'copy', '-metadata:s:a:0', 'title=Audio Description',
          '-disposition:a:0', 'visual_impaired', '-metadata:s:a:1', 'language=eng',
          '-disposition:a:1', 'default', '-metadata:s:a:2', 'title=Commentary',
          '-disposition:a:2', 'comment', video)
      run('-i', video, '-map', '0:a:1', '-ar', da.AUDIO_SAMPLE_RATE, '-ac', '2', track)
      duration = da.parse_audio_from_file(str(track)).shape[1]/da.AUDIO_SAMPLE_RATE
      ends = np.array([0., duration])
      pts = np.linspace(0., duration, 4400)
      path = np.column_stack((pts, pts, np.zeros_like(pts), np.ones_like(pts)))
      with patch.object(da, 'align', return_value=(ends, ends, 100., path, 1.)), \
           patch.object(da, 'PLOT_ALIGNMENT_TO_FILE', False), contextlib.redirect_stdout(io.StringIO()):
        status = da.combine(str(video), str(track), stretch_audio=True, yes=True,
                            output_dir=str(base/'out'), validation_manifest=manifest, replace_ad=True)
      self.assertEqual(status, 0)
      data = json.loads(manifest.read_text(encoding='utf8'))
      m = data['metrics']
      self.assertEqual(m['replaced_ad_stream_index'], 1)
      self.assertEqual(m['reference_audio_ordinal'], 1)
      self.assertEqual(m['original_stream_preservation']['status'], 'passed')
      out = Path(data['output_path'])
      self.assertTrue(video.exists())
      self.assertNotEqual(video, out)
      def payload(src, index):
        return run('-i', src, '-map', index, '-c', 'copy', '-f', 'hash', '-')
      for before, after in [('0:v', '0:v'), ('0:a:1', '0:a:0'), ('0:a:2', '0:a:1'), ('0:s', '0:s')]:
        self.assertEqual(payload(video, before), payload(out, after))
      self.assertNotEqual(payload(video, '0:a:0'), payload(out, '0:a:2'))
      self.assertEqual(da.get_stream_count(str(out), 'a'), 3)
