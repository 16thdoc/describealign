import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import numpy as np

import describealign as da


def peak(t, status='passed', lag=0., correlation=.9, separation=.3):
  return dict(video_seconds=t, status=status, lag_seconds=lag,
              correlation=correlation, peak_separation=separation)


def weak(t):
  return peak(t, 'inconclusive', .19, .4, .01)


def good(t, source):
  return peak(t)


class SyncRecheckTests(unittest.TestCase):
  def setUp(self):
    self.metrics = dict(first_replaced_video_seconds=3., last_replaced_video_seconds=103.,
                        first_matched_video_seconds=4., last_matched_video_seconds=101.,
                        source_ad_intro_trim_seconds=0., source_ad_tail_trim_seconds=.1,
                        replacement_span_count=1, audio_retimed=False,
                        supported_window_fraction=.87, max_unverified_overlap_seconds=20.,
                        intro_original_seconds=3., tail_original_seconds=.1)
    self.windows = [peak(21.5), weak(51.5), peak(81.5)]
    self.reasons = []

  def run_check(self, probe=good, tail=None):
    return da.recheck_sync(self.metrics, self.reasons, self.windows, tail, probe)

  def test_clean_does_not_decode_extra_windows(self):
    self.windows[1] = peak(51.5)
    result = self.run_check(Mock(side_effect=AssertionError))
    self.assertEqual(result['status'], 'passed')
    self.assertNotIn('recheck', result)
    self.assertEqual(self.reasons, [])

  def test_replace_only_weak_slot_and_preserve_original_evidence(self):
    def probe(start, source):
      return weak(start) if start < 51.5 else peak(start, lag=.08)
    result = self.run_check(probe)
    retry = result['recheck']
    self.assertEqual(result['status'], 'passed')
    self.assertEqual(self.reasons, [])
    self.assertEqual(retry['initial_reasons'], ['post_render_sync_unverified'])
    self.assertEqual(retry['initial_shared_windows'][1], weak(51.5))
    self.assertEqual([w['video_seconds'] for w in result['shared_windows']], [21.5, 58.5, 81.5])
    self.assertEqual(len(retry['checks']['interior_1']), 2)

  def test_cannot_average_away_a_reliable_lag(self):
    for lag in (-.09, .24):
      with self.subTest(lag=lag):
        self.reasons = []
        self.windows[1] = peak(51.5, 'inconclusive', lag)
        self.assertNotIn('recheck', self.run_check(Mock(side_effect=AssertionError)))
        self.assertIn('post_render_sync_unverified', self.reasons)
        self.reasons = []
        self.windows[1] = weak(51.5)
        result = self.run_check(lambda t, s: peak(t) if t < 51.5 else peak(t, 'inconclusive', lag))
        self.assertEqual(result['status'], 'review_required')
        self.assertEqual(result['shared_windows'], self.windows)
        self.assertIn('post_render_sync_unverified', self.reasons)

  def test_weak_boundary_requires_placement_and_shared_sound(self):
    self.metrics['last_matched_video_seconds'] = 91.
    self.windows[1] = peak(51.5)
    for shared, placed in ((True, True), (True, False), (False, True), (False, False)):
      with self.subTest(shared=shared, placed=placed):
        self.reasons = ['unverified_overlap_boundary']
        def probe(t, source):
          if source is not None:
            self.assertAlmostEqual(source, t-3.)
            return peak(t) if placed else weak(t)
          return peak(t) if shared and t < 90. else weak(t)
        result = self.run_check(probe)
        self.assertEqual(not self.reasons, shared and placed)
        self.assertEqual(result['recheck']['status']=='passed', shared and placed)
        self.assertEqual(len(result['recheck']['checks']['end']), 5)
        self.assertEqual(result['shared_windows'], self.windows)

  def test_both_ends_are_independent_and_head_trim_is_applied(self):
    self.metrics.update(first_matched_video_seconds=17., last_matched_video_seconds=91.,
                        first_replaced_video_seconds=0., intro_original_seconds=0.,
                        source_ad_intro_trim_seconds=3.94)
    self.reasons = ['unverified_overlap_boundary']
    result = self.run_check(lambda t, s: weak(t) if s is not None and t < 1. else peak(t))
    checks = result['recheck']['checks']
    self.assertAlmostEqual(checks['start_placement'][0]['source_seconds'], 4.34)
    self.assertIn('unverified_overlap_boundary', self.reasons)
    self.assertNotIn('post_render_sync_unverified', self.reasons)

  def test_gap_needs_a_shared_anchor_in_every_weak_interval(self):
    self.metrics.update(max_unverified_overlap_seconds=54., unsupported_ranges_seconds=[[5., 59.], [64., 99.]])
    for failed in (False, True):
      with self.subTest(failed=failed):
        self.reasons = ['insufficient_overlap_support']
        result = self.run_check(lambda t, s: weak(t) if failed and t > 65 else peak(t))
        checks = result['recheck']['checks']
        self.assertEqual(len(checks['gap_0']), 1)
        self.assertAlmostEqual(checks['gap_0'][0]['video_seconds'], 30.5)
        self.assertEqual(len(checks['gap_1']), 3)
        self.assertEqual('insufficient_overlap_support' in self.reasons, failed)

  def test_sparse_global_support_or_unknown_gaps_cannot_be_cleared(self):
    for fraction, longest, gaps in ((.74, 55., [[8., 63.]]), (.9, 61., [[20., 81.]]), (.9, 54., [])):
      self.metrics.update(supported_window_fraction=fraction, max_unverified_overlap_seconds=longest,
                          unsupported_ranges_seconds=gaps)
      self.reasons = ['insufficient_overlap_support']
      result = self.run_check()
      self.assertEqual(result['status'], 'passed')
      self.assertEqual(result['recheck']['status'], 'review_required')
      self.assertEqual(self.reasons, ['insufficient_overlap_support'])

  def test_short_or_retimed_or_edited_input_is_ineligible(self):
    initial = self.metrics.copy()
    for change in (dict(replacement_span_count=2), dict(audio_retimed=True),
                   dict(last_replaced_video_seconds=24.), dict(source_ad_intro_trim_seconds=60.)):
      self.metrics = dict(initial, **change)
      self.reasons = []
      self.assertNotIn('recheck', self.run_check(Mock(side_effect=AssertionError)))
      self.assertTrue(self.reasons)

  def test_hard_failures_do_not_trigger_a_retry(self):
    for reason in ('interior_gap_or_edit_jump', 'post_render_decode_failed', 'nonmonotonic_alignment',
                   'original_stream_preservation_unverified', 'unsupported_rate', 'unverified_ad_trim',
                   'original_soundtrack_duration_differs', 'pitch_correction_disabled', 'future_reason'):
      self.reasons = [reason]
      result = self.run_check(Mock(side_effect=AssertionError))
      self.assertNotIn('recheck', result)
      self.assertEqual(self.reasons, [reason, 'post_render_sync_unverified'])

  def test_splice_and_restored_tail_must_pass_in_place(self):
    self.metrics['tail_original_seconds'] = 4.
    self.windows.append(peak(99.8))
    for tail in (None, weak(103.15)):
      self.reasons = []
      self.assertNotIn('recheck', self.run_check(Mock(side_effect=AssertionError), tail))
      self.assertTrue(self.reasons)
    self.reasons = []
    self.assertEqual(self.run_check(tail=peak(103.15))['status'], 'passed')
    self.windows[3] = weak(99.8)
    self.reasons = []
    self.assertNotIn('recheck', self.run_check(Mock(side_effect=AssertionError), peak(103.15)))

  def test_recheck_failure_keeps_warning_and_partial_evidence(self):
    result = self.run_check(Mock(side_effect=[peak(44.5), OSError('decode')]))
    self.assertEqual(result['status'], 'review_required')
    self.assertEqual(result['recheck']['checks']['interior_1'], [peak(44.5)])
    self.assertIn('post_render_decode_failed', self.reasons)

  def test_references_survive_in_place_render(self):
    movie = np.arange(250).reshape((2, 125))
    ad = movie.copy() + 500
    with patch.object(da, 'AUDIO_SAMPLE_RATE', 10):
      samples = da.freeze_sync_references({'start': [(2., None)], 'start_placement': [(2., 3.)]}, movie, ad)
    movie.fill(0)
    ad.fill(0)
    self.assertEqual(samples[2., None][0, 0], 20)
    self.assertEqual(samples[2., 3.][0, 0], 530)
    self.assertEqual(samples[2., 3.].shape, (2, 30))

  def test_repaired_manifest_uses_real_decoded_neighbours(self):
    # Use the repository clip as both inputs. Make just the middle reference
    # uninformative, leaving the actual rendered video and every retry intact.
    clip = Path(__file__).resolve().parents[1] / 'test_media' / 'ask_dad_trimmed.mp4'
    primary = da.get_sync_windows

    def lose_middle(metrics, pcm):
      shared, tail = primary(metrics, pcm)
      shared[1][1].fill(0)
      return shared, tail

    with tempfile.TemporaryDirectory() as tmp:
      root = Path(tmp)
      track = root / 'control.wav'
      subprocess.run([da.get_ffmpeg(), '-v', 'error', '-i', str(clip), '-map', '0:a:0',
                      '-ac', '2', '-ar', str(da.AUDIO_SAMPLE_RATE), str(track)], check=True)
      length = da.parse_audio_from_file(str(track)).shape[1]/da.AUDIO_SAMPLE_RATE
      times = np.array([0., length])
      support = np.linspace(0., length, 4201)
      path = np.column_stack((support, support, np.zeros_like(support), np.ones_like(support)))
      manifest = root / 'validation.json'
      with patch.object(da, 'align', return_value=(times, times, 100., path, 1.)), \
           patch.object(da, 'PLOT_ALIGNMENT_TO_FILE', False), \
           patch.object(da, 'get_sync_windows', side_effect=lose_middle), \
           contextlib.redirect_stdout(io.StringIO()):
        status = da.combine(str(clip), str(track), stretch_audio=True, yes=True,
                            output_dir=str(root/'out'), validation_manifest=manifest)
      self.assertEqual(status, 0)
      result = json.loads(manifest.read_text(encoding='utf-8'))
      sync = result['metrics']['post_render_sync']
      self.assertEqual(result['verdict'], 'qualified', result)
      self.assertEqual(sync['recheck']['initial_shared_windows'][1]['status'], 'inconclusive')
      self.assertEqual(len(sync['shared_windows']), 3)
      self.assertTrue(all(w['status']=='passed' for w in sync['shared_windows']))
      self.assertIn(sync['shared_windows'][1], sync['recheck']['checks']['interior_1'])


if __name__ == '__main__':
  unittest.main()
