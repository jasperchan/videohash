import os
import re
import shlex
from shutil import which
from subprocess import PIPE, Popen, check_output, run, TimeoutExpired
from typing import Optional, Union
from .videoduration import video_duration
from collections import Counter

from .exceptions import (
    FFmpegError,
    FFmpegFailedToExtractFrames,
    FFmpegNotFound,
    FramesExtractorOutPutDirDoesNotExist,
)
from .utils import does_path_exists

# python module to extract the frames from the input video.
# Uses the FFmpeg Software to extract the frames.


class FramesExtractor:

    """
    Extract frames from the input video file and save at the output directory(frame storage directory).
    """

    def __init__(
        self,
        video_path: str,
        output_dir: str,
        interval: Union[int, float] = 1,
        ffmpeg_path: Optional[str] = None,
        threads: Optional[int] = None,
        duration: Optional[int] = None
    ) -> None:
        """
        Raises Exeception if video_path does not exists.
        Raises Exeception if output_dir does not exists or if not a directory.

        Checks  the ffmpeg installation and the path; thus ensure that we can use it.

        :return: None

        :rtype: NoneType

        :param video_path: absolute path of the video

        :param output_dir: absolute path of the directory
                           where to save the frames.

        :param interval: interval is seconds. interval must be an integer.
                         Extract one frame every given number of seconds.
                         Default is 1, that is one frame every second.

        :param ffmpeg_path: path of the ffmpeg software if not in path.

        """
        self.video_path = video_path
        self.output_dir = output_dir
        self.interval = interval
        self.ffmpeg_path = ""
        self.threads_arg = ['-threads', str(threads)] if threads else []
        self.duration_arg = ['-t', str(duration)] if duration else []
        if ffmpeg_path:
            self.ffmpeg_path = ffmpeg_path

        if not does_path_exists(self.video_path):
            raise FileNotFoundError(
                f"No video found at '{self.video_path}' for frame extraction."
            )

        if not does_path_exists(self.output_dir):
            raise FramesExtractorOutPutDirDoesNotExist(
                f"No directory called '{self.output_dir}' found for storing the frames."
            )

        self._check_ffmpeg()

        self.extract()

    def _check_ffmpeg(self) -> None:
        """
        Checks the ffmpeg path and runs 'ffmpeg -version' to verify that the
        software, ffmpeg is found and works.

        :return: None

        :rtype: NoneType
        """

        if not self.ffmpeg_path:

            if not which("ffmpeg"):

                raise FFmpegNotFound(
                    "FFmpeg is not on the system path. Install FFmpeg and add it to the path."
                    + "Or you can also pass the path via the 'ffmpeg_path' parameter."
                )
            else:

                self.ffmpeg_path = str(which("ffmpeg"))

        # Check the ffmpeg
        try:
            # check_output will raise FileNotFoundError if it does not finds the ffmpeg
            output = check_output([str(self.ffmpeg_path), "-version"]).decode()

        except FileNotFoundError:
            raise FFmpegNotFound(f"FFmpeg not found at '{self.ffmpeg_path}'.")

        else:

            if "ffmpeg version" not in output:
                raise FFmpegError(
                    f"ffmpeg at '{self.ffmpeg_path}' is not really ffmpeg. Output of ffmpeg -version is \n'{output}'."
                )

    @staticmethod
    def detect_crop(
        video_path: Optional[str] = None,
        frames: int = 3,
        ffmpeg_path: Optional[str] = None,
        threads_arg: Optional[list[str]] = [],
        prefilter: Optional[str] = None,
        sizes: Optional[set] = None
    ) -> str:
        """
        Detects the amount of cropping to remove black bars.

        The method uses [ffmpeg.git] / libavfilter /vf_cropdetect.c
        to detect_crop for some fixed intervals.

        The mode of the detected crops is selected as the crop required.

        :return: FFmpeg argument -vf filter and confromable crop parameter.

        :rtype: str
        """

        # We look upto the 120th minute into the video to detect the most
        # precise crop value
        time_start_list = [
            2,
            5,
            10,
            20,
            40,
            100,
            300,
            600,
            1200,
            2400,
            7200,
            14400,
        ]

        # reduce list by duration
        duration = video_duration(video_path)
        if duration:
            time_start_list = [d for d in time_start_list if d < duration]

        crop_list = []

        for start_time in time_start_list:

            command = [
                ffmpeg_path,
                *threads_arg,
                '-ss', str(start_time),
                '-i', str(video_path),
                '-vframes', str(frames),
                '-vf', f'{prefilter},cropdetect' if prefilter else 'cropdetect',
                '-f', 'null', '-'
            ]

            try:
                output = run(command, capture_output=True, timeout=10)
                crop_output = (output.stdout.decode(errors='ignore') + output.stderr.decode(errors='ignore'))
            except TimeoutExpired as e:
                crop_output = (str(e.stdout) + str(e.stderr))

            # crop detect is kinda wonky because some files don't seem to seek properly
            # we filter for crops that only impact top & bottom
            matches = re.findall(
                r"crop\=[0-9]{1,4}:[0-9]{1,4}:0:[0-9]{1,4}",
                crop_output
            )

            for match in matches:
                crop_list.append(match)

            # the frame size at this point of the file, as ffmpeg states it
            # for the stream it writes; a caller passes `sizes` to learn
            # whether the picture changes size along the way
            if sizes is not None:
                written = re.search(
                    r"Output #0.*?Video:.*?, (\d{2,5}x\d{2,5})[ ,\[]",
                    crop_output, re.S
                )
                if written:
                    sizes.add(written.group(1))

        crop = []
        if crop_list:
            crop = ['-vf', str(Counter(crop_list).most_common()[0][0])]

        return crop

    def fit_to_declared_size(self) -> Optional[str]:
        """
        The filter that fits every frame to the size the video stream
        declares: scaled down to fit, centred, padded. It is the filter a
        normalizing conversion applies, so that a file and its normalized
        conversion give the same frames.

        :return: the filter, or None when the size cannot be read.
        """
        output = run([self.ffmpeg_path, '-i', self.video_path], capture_output=True)
        text = output.stdout.decode(errors='ignore') + output.stderr.decode(errors='ignore')
        match = re.search(r"Stream #.*Video:.*?, (\d{2,5})x(\d{2,5})[ ,\[]", text)
        if not match:
            return None
        width, height = match.group(1), match.group(2)
        return (
            f'scale={width}:{height}:force_original_aspect_ratio=decrease,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1'
        )

    def extract(self) -> None:
        """
        Extract the frames at every n seconds where n is the
        integer set to self.interval.

        :return: None

        :rtype: NoneType
        """

        ffmpeg_path = self.ffmpeg_path
        video_path = self.video_path
        output_dir = self.output_dir

        sizes = set()
        crop = FramesExtractor.detect_crop(
            video_path=video_path, frames=3, ffmpeg_path=ffmpeg_path, threads_arg=self.threads_arg,
            sizes=sizes
        )

        # A file whose picture keeps one size gets the command every hash so
        # far was made with, and its frames are taken whenever it yields any.
        #
        # A picture that changes size mid-stream is first fitted, frame by
        # frame, to the size the stream declares, the way a conversion that
        # normalizes the file does, and the crop is detected on those frames.
        # The file then hashes like its normalized conversion. Without this
        # each size was squeezed to the square on its own, and a crop detected
        # on the larger part did not fit the smaller frames the file opens
        # with ("Invalid too big or non positive size": no frames at all).
        #
        # Colour tags of "reserved" (seen on AV1) are refused by the scaler
        # ("Unsupported input ... prim:reserved"): when the first command
        # yields nothing they are restated, with the crop kept so the hash
        # still matches a copy of the same video with usable tags.
        retag = 'setparams=color_primaries=bt709:color_trc=bt709'

        def normalized():
            fit = self.fit_to_declared_size()
            if not fit:
                return None
            fitted_crop = FramesExtractor.detect_crop(
                video_path=video_path, frames=3, ffmpeg_path=ffmpeg_path,
                threads_arg=self.threads_arg, prefilter=fit
            )
            return ['-vf', ','.join([fit] + fitted_crop[1:])]

        attempts = []
        if len(sizes) > 1:
            attempts.append(normalized)
        attempts.append(lambda: crop)
        if crop:
            attempts.append(lambda: ['-vf', f'{retag},{crop[1]}'])
        if len(sizes) <= 1:
            attempts.append(normalized)
        if crop:
            attempts.append(lambda: [])
        attempts.append(lambda: ['-vf', retag])

        for attempt in attempts:
            filters = attempt()
            if filters is None:
                continue
            command = [
                ffmpeg_path,
                *self.threads_arg,
                '-i', video_path,
                *filters,
                '-s', '144x144',
                *self.duration_arg,
                '-r', str(self.interval),
                f'{output_dir}video_frame_%07d.jpeg'
            ]
            output = run(command, capture_output=True)
            if len(os.listdir(self.output_dir)) > 0:
                break

        if len(os.listdir(self.output_dir)) == 0:
            raise FFmpegFailedToExtractFrames(
                f"FFmpeg could not extract any frames.\n{command}\n{output.stdout.decode(errors='ignore')}\n{output.stderr.decode(errors='ignore')}"
            )
