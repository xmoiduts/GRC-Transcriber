from src.transcriber_core.audio_size_checker import probe_info_from_file


def probe_media_file(file_path):
    """
    Probes the media file to get its duration, audio bitrate, and format information.

    :param file_path: Path to the media file
    :return: Tuple (duration, audio_bitrate, can_copy_codec)
    """
    info = probe_info_from_file(file_path)
    return info.duration, info.audio_bitrate, info.can_copy_codec
