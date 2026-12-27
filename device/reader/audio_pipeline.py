"""Opt-in assembly for timestamped playback and echo-cancelled monitoring."""

from contextlib import closing
from functools import partial

from .adapters.alsa_reference_input import NativeAlsaTimedInput
from .adapters.alsa_reference_output import NativeAlsaReferenceOutput
from .speech.echo import SpeexEchoCanceller
from .speech.monitor import SpeechMonitor
from .speech.reference import PlaybackReference


class TimedEchoInput:
    """Create a canceller per capture session and use the source's end clock."""

    def __init__(self, source, reference, canceller_factory=SpeexEchoCanceller):
        self.source, self.reference, self.canceller_factory = source, reference, canceller_factory

    def chunks(self, *, cancel=None):
        with self.canceller_factory() as canceller:
            with closing(self.source.chunks(cancel=cancel)) as chunks:
                for capture in chunks:
                    end = self.source.last_capture_end
                    reference = (None if end is None else
                                 self.reference.read(capture_end=end, byte_count=len(capture)))
                    yield canceller.process(capture, reference)


class EchoAudioPipeline:
    """Share one reference between narration, answers and the speech monitor.

    The host supplies calibrated offsets. Use output_factory for both narration
    and answer players, and monitor_factory for ReaderLoop. This is opt-in until
    the actual audio devices have been calibrated and tested together.
    """

    def __init__(self, *, capture_device, capture_offset, output_offset, monitor_options=None,
                 source_factory=NativeAlsaTimedInput, output_class=NativeAlsaReferenceOutput,
                 canceller_factory=SpeexEchoCanceller):
        self.reference = PlaybackReference()
        self.capture_device, self.capture_offset = capture_device, capture_offset
        self.source_factory, self.canceller_factory = source_factory, canceller_factory
        self.monitor_options = dict(monitor_options or {})
        self.output_factory = partial(output_class, reference=self.reference, output_offset=output_offset)

    def monitor_factory(self):
        source = self.source_factory(self.capture_device, capture_offset=self.capture_offset)
        return SpeechMonitor(TimedEchoInput(source, self.reference, self.canceller_factory), **self.monitor_options)
