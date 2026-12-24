import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import wave

import numpy as np
import scipy.ndimage

import describealign as da


RATE = da.AUDIO_SAMPLE_RATE
CLIP = Path(__file__).resolve().parents[1] / 'test_media' / 'ask_dad_trimmed.mp4'


def features_with_drift(shift, length=90):
  """Two channels of timing features at 100 Hz with a known change of clock."""
  ticks = np.arange(length*100)
  raw = np.random.default_rng(43).random((length*100, 2))
  movie = scipy.ndimage.gaussian_filter1d(raw, 1.2, axis=0)
  offset = np.interp(ticks, [0, 1800, 3300, 4800, 6300, len(ticks)-1],
                     [0, 0, shift, shift, 0, 0])
  ad = np.column_stack([np.interp(ticks, ticks+offset, col) for col in movie.T])
  return movie, ad


def run_fit(movie, ad, spans=None, reasons=None):
  if spans is None:
    end = len(movie)*RATE//100
    spans = [(0, end, 0, end)]
  if reasons is None:
    reasons = []
  metrics = {}
  corrected = da.refine_alignment(spans, movie, ad, metrics, reasons)
  return corrected, metrics['adaptive_alignment'], reasons


class AdaptiveTimingTests(unittest.TestCase):
  def test_stable_audio_keeps_identical_plan_without_extra_probes(self):
    spans, report, reasons = run_fit(*features_with_drift(0))
    self.assertEqual(spans, [(0, 90*RATE, 0, 90*RATE)])
    self.assertFalse(reasons)
    self.assertGreaterEqual(report['survey_probes'], 6)
    self.assertEqual(report['extra_probes'], 0)

  def test_local_early_and_late_drift_improve_without_moving_either_endpoint(self):
    for shift in (12, -12):
      with self.subTest(shift=shift):
        movie, ad = features_with_drift(shift)
        spans, report, reasons = run_fit(movie, ad)
        self.assertEqual(reasons, [])
        self.assertGreater(report['extra_probes'], 0)
        change, = report['corrections']
        self.assertGreaterEqual(len(change['independent_checks']), 2)
        self.assertEqual((spans[0][0], spans[0][2]), (0, 0))
        self.assertEqual((spans[-1][1], spans[-1][3]), (90*RATE, 90*RATE))
        for a, b, v, w in spans:
          self.assertGreater(b, a)
          self.assertGreater(w, v)
          self.assertLessEqual(abs((b-a)/(w-v)-1), da.MAX_RATE_RATIO_DIFF_ALIGN)
        for left, right in zip(spans, spans[1:]):
          self.assertEqual((left[1], left[3]), (right[0], right[2]))
        self.assertTrue(any(round(x*100)==shift for x in change['offsets_seconds']))
        result = da.probe_fit(movie, ad, change['video_seconds'], change['audio_seconds'], 41.)
        self.assertEqual(result['status'], 'passed')
        self.assertLess(abs(result['lag_seconds']), .02)

  def test_gap_between_different_edits_stays_original(self):
    movie, ad = features_with_drift(12, length=170)
    initial = [(0, 90*RATE, 0, 90*RATE), (105*RATE, 170*RATE, 105*RATE, 170*RATE)]
    parts, report, reasons = run_fit(movie, ad, initial, ['interior_gap_or_edit_jump'])
    self.assertEqual(len(report['corrections']), 1)
    self.assertEqual(reasons, ['interior_gap_or_edit_jump'])
    self.assertTrue(all(w <= 90*RATE or v >= 105*RATE for a, b, v, w in parts))
    self.assertEqual(sum(w-v for a, b, v, w in parts), 155*RATE)

  def test_isolated_spike_and_conflicting_signs_do_not_warp_audio(self):
    movie, ad = features_with_drift(0)
    ad[3110:3490] = movie[3098:3478]
    spans, report, reasons = run_fit(movie, ad)
    self.assertTrue(report['outliers'])
    self.assertTrue(report['extra_probes'])
    self.assertEqual(len(spans), 1)
    self.assertEqual(reasons, [])
    peaks = {i: dict(correlation=.92, peak_separation=.5, lag_seconds=lag)
             for i, lag in enumerate([.11, -.11, .11, -.11, .11, .11])}
    self.assertEqual(list(da.drift_runs(peaks)), [])

  def test_silence_cannot_supply_anchors(self):
    movie, ad = features_with_drift(12)
    movie[:2100] = ad[:2100] = 0
    spans, report, reasons = run_fit(movie, ad)
    self.assertFalse(report['corrections'])
    self.assertEqual(len(spans), 1)
    self.assertIn('adaptive_drift_unresolved', reasons)
    self.assertEqual(len(report['unresolved']), 1)

  def test_unseen_evidence_must_confirm_improvement(self):
    movie, ad = features_with_drift(12)
    original = da.probe_fit
    def contradict(*args):
      if len(args) == 6 and args[-1] == 2. and len(args[2]) > 2:
        return dict(status='inconclusive', correlation=.9, peak_separation=.1, lag_seconds=.13)
      return original(*args)
    with patch.object(da, 'probe_fit', side_effect=contradict):
      spans, report, reasons = run_fit(movie, ad)
    self.assertEqual(len(spans), 1)
    self.assertTrue(report['unresolved'])
    self.assertIn('adaptive_drift_unresolved', reasons)

  def test_consistent_but_unbounded_offset_requires_review(self):
    movie, _ = features_with_drift(0)
    ad = np.roll(movie, 14, axis=0)
    spans, report, reasons = run_fit(movie, ad)
    self.assertEqual(len(spans), 1)
    self.assertIn('adaptive_drift_unresolved', reasons)

  def test_repair_cannot_degrade_a_previously_good_check(self):
    movie, ad = features_with_drift(12)
    original = da.probe_fit
    def degrade(*args):
      if len(args) == 6 and args[-1] == 2. and args[4] < 28:
        return dict(status='passed', correlation=.92, peak_separation=.5,
                    lag_seconds=.07 if len(args[2]) > 2 else 0.)
      return original(*args)
    with patch.object(da, 'probe_fit', side_effect=degrade):
      spans, report, reasons = run_fit(movie, ad)
    self.assertEqual(len(spans), 1)
    self.assertFalse(report['corrections'])
    self.assertIn('adaptive_drift_unresolved', reasons)

  def test_unverified_final_mux_blocks_qualification(self):
    metrics = dict(tail_original_seconds=0., adaptive_alignment={'corrections':[{}]})
    shared = [(t, None) for t in (10., 20., 30.)]
    def probe(path, index, pcm, start):
      return dict(video_seconds=start, status='inconclusive' if start == 17. else 'passed')
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      output = base/'output.mkv'
      output.touch()
      manifest = base/'validation.json'
      with patch.object(da.ffmpeg, 'probe', return_value={}), \
           patch.object(da, 'verify_original_streams', return_value={'status':'passed'}), \
           patch.object(da, 'check_rendered_window', side_effect=probe):
        da.write_validation_manifest(manifest, 'movie.mkv', 'description.mp3', output,
                                     metrics, [], (shared, None), {'streams':[]},
                                     correction_refs=[(17., None)])
      result = json.loads(manifest.read_text(encoding='utf8'))
      self.assertIn('adaptive_render_unverified', result['reasons'])
      self.assertEqual(result['verdict'], 'review_required')


class TailAndRenderTests(unittest.TestCase):
  @classmethod
  def setUpClass(cls):
    cls.original = da.parse_audio_from_file(str(CLIP), 2, preferred_language=True)

  def test_short_tail_uses_only_the_restored_material(self):
    for duration in (.251, .35, .602, .949):
      with self.subTest(duration=duration):
        end = 30*RATE
        length = round(duration*RATE)
        metrics = dict(first_replaced_video_seconds=0., last_replaced_video_seconds=30.,
                       tail_original_seconds=duration)
        _, (start, pcm) = da.get_sync_windows(metrics, self.original[:, :end+length])
        self.assertGreater(start, 30.)
        self.assertLessEqual(start+pcm.shape[1]/RATE, 30.+duration+1/RATE)
        with patch.object(da, 'decode_rendered_audio', return_value=pcm*.6):
          result = da.check_short_tail('output', 1, pcm, start)
        self.assertEqual(result['status'], 'passed', result)
        self.assertEqual(result['lag_seconds'], 0.)

  def test_short_tail_rejects_truncation_silence_and_wrong_audio(self):
    ref = self.original[:,30*RATE:30*RATE+int(.6*RATE)]
    silence = np.zeros_like(ref)
    for src, observed in [(ref, ref[:,:1000]), (silence, silence), (ref, silence),
                          (ref, np.roll(ref, round(.095*RATE), axis=1))]:
      with patch.object(da, 'decode_rendered_audio', return_value=observed):
        result = da.check_short_tail('output', 1, src, 30.)
      self.assertEqual(result['status'], 'inconclusive', result)

  def test_real_render_verifies_local_repair_and_short_tail(self):
    # Shift only the middle of the existing fixture and leave 602ms of original audio.
    length = self.original.shape[1]-round(.602*RATE)
    seconds = np.array([0., length/RATE])
    t = np.array([0., 18., 48., 63., 93., seconds[-1]])
    x = t+np.array([0., 0., .12, .12, 0., 0.])
    ix = np.arange(length)
    source = np.interp(ix, x*RATE, t*RATE)
    ad = np.stack([np.interp(source, ix, ch[:length]) for ch in self.original], axis=1)
    del source, ix
    support = np.linspace(0., seconds[-1], 4201)
    path = np.column_stack((support, support, np.zeros_like(support), np.ones_like(support)))
    with tempfile.TemporaryDirectory() as tmp:
      base = Path(tmp)
      track = base/'control.wav'
      with wave.open(str(track), 'wb') as f:
        f.setparams((2, 2, RATE, 0, 'NONE', 'not compressed'))
        f.writeframes(ad.astype('<i2').tobytes())
      manifest = base/'result.json'
      with patch.object(da, 'align', return_value=(seconds, seconds, 100., path, 1.)), \
           patch.object(da, 'PLOT_ALIGNMENT_TO_FILE', False), contextlib.redirect_stdout(io.StringIO()):
        status = da.combine(str(CLIP), str(track), stretch_audio=True, yes=True,
                            output_dir=str(base/'out'), validation_manifest=manifest)
      self.assertEqual(status, 0)
      data = json.loads(manifest.read_text(encoding='utf8'))
      m = data['metrics']
      self.assertEqual(len(m['adaptive_alignment']['corrections']), 1)
      check, = m['adaptive_alignment']['rendered_checks']
      self.assertEqual(check['status'], 'passed', check)
      tail = m['post_render_sync']['restored_tail_window']
      self.assertEqual(tail['method'], 'restored_waveform')
      self.assertEqual(tail['status'], 'passed', tail)
      self.assertEqual(m['original_stream_preservation']['status'], 'passed')
      self.assertEqual(data['verdict'], 'qualified', data['reasons'])


if __name__ == '__main__':
  unittest.main()
