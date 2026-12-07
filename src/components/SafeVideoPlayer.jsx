import { useEffect, useRef, useState } from 'react';
import { Pause, Play, RotateCcw, RotateCw, Volume2, VolumeX } from 'lucide-react';

function formatTime(seconds) {
  const value = Number.isFinite(seconds) && seconds > 0 ? seconds : 0;
  return `${Math.floor(value / 60)}:${String(Math.floor(value % 60)).padStart(2, '0')}`;
}

export default function SafeVideoPlayer({
  src,
  className = '',
  onLoadedMetadata,
  videoClassName = '',
  compact = false,
}) {
  const videoRef = useRef(null);
  const wrapperRef = useRef(null);
  const controlsTimerRef = useRef(null);
  const lastVolumeRef = useRef(1);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [controlsVisible, setControlsVisible] = useState(true);
  const [wrapperWidth, setWrapperWidth] = useState(0);
  const [muted, setMuted] = useState(false);
  const [volume, setVolume] = useState(1);

  useEffect(() => {
    if (controlsTimerRef.current !== null) {
      window.clearTimeout(controlsTimerRef.current);
      controlsTimerRef.current = null;
    }
    const video = videoRef.current;
    if (video) {
      video.pause();
      try { video.currentTime = 0; } catch {}
      video.volume = 1;
      video.muted = false;
    }
    lastVolumeRef.current = 1;
    setCurrentTime(0);
    setDuration(0);
    setPlaying(false);
    setControlsVisible(true);
    setMuted(false);
    setVolume(1);
  }, [src]);

  useEffect(() => {
    const wrapper = wrapperRef.current;
    if (!wrapper || typeof ResizeObserver === 'undefined') return undefined;
    const observer = new ResizeObserver(([entry]) => setWrapperWidth(entry.contentRect.width));
    observer.observe(wrapper);
    return () => observer.disconnect();
  }, []);

  useEffect(() => () => {
    if (controlsTimerRef.current !== null) window.clearTimeout(controlsTimerRef.current);
  }, []);

  function clearControlsTimer() {
    if (controlsTimerRef.current !== null) {
      window.clearTimeout(controlsTimerRef.current);
      controlsTimerRef.current = null;
    }
  }

  function showControls() {
    setControlsVisible(true);
    clearControlsTimer();
    if (!videoRef.current || videoRef.current.paused) return;
    controlsTimerRef.current = window.setTimeout(() => {
      let keyboardFocusedControl = false;
      try {
        const activeElement = document.activeElement;
        keyboardFocusedControl = wrapperRef.current?.contains(activeElement)
          && activeElement.matches(':focus-visible');
      } catch {}
      if (keyboardFocusedControl) {
        showControls();
        return;
      }
      if (videoRef.current && !videoRef.current.paused) setControlsVisible(false);
      controlsTimerRef.current = null;
    }, 2500);
  }

  function pauseControls() {
    clearControlsTimer();
    setPlaying(false);
    setControlsVisible(true);
  }

  function togglePlayback() {
    const video = videoRef.current;
    if (!video) return;
    if (video.paused) video.play().catch(() => setPlaying(false));
    else video.pause();
  }

  function seekBy(seconds) {
    const video = videoRef.current;
    if (!video) return;
    video.currentTime = Math.max(0, Math.min(video.duration || 0, video.currentTime + seconds));
    setCurrentTime(video.currentTime);
  }

  function setVideoVolume(value) {
    const video = videoRef.current;
    const nextVolume = Number(value);
    setVolume(nextVolume);
    setMuted(nextVolume === 0);
    if (nextVolume > 0) lastVolumeRef.current = nextVolume;
    if (video) {
      video.volume = nextVolume;
      video.muted = nextVolume === 0;
    }
  }

  function toggleMute() {
    const video = videoRef.current;
    if (!video) return;
    const nextMuted = !video.muted;
    if (!nextMuted && video.volume === 0) {
      video.volume = lastVolumeRef.current;
      setVolume(lastVolumeRef.current);
    }
    video.muted = nextMuted;
    setMuted(nextMuted);
  }

  const controlChildrenClass = !playing || controlsVisible ? 'pointer-events-auto' : 'pointer-events-none';

  return (
    <div
      ref={wrapperRef}
      className={`relative overflow-hidden ${className}`}
      onContextMenu={(event) => event.preventDefault()}
      onPointerMove={showControls}
      onPointerDown={showControls}
      onTouchStart={showControls}
      onKeyDown={showControls}
      onFocusCapture={showControls}
    >
      <video
        ref={videoRef}
        src={src}
        playsInline
        preload="metadata"
        controlsList="nodownload noplaybackrate noremoteplayback"
        disablePictureInPicture
        disableRemotePlayback
        onContextMenu={(event) => event.preventDefault()}
        onClick={togglePlayback}
        onLoadedMetadata={(event) => {
          setDuration(Number.isFinite(event.currentTarget.duration) ? event.currentTarget.duration : 0);
          onLoadedMetadata?.(event);
        }}
        onTimeUpdate={(event) => setCurrentTime(event.currentTarget.currentTime)}
        onPlay={() => {
          setPlaying(true);
          showControls();
        }}
        onPause={pauseControls}
        onEnded={pauseControls}
        onVolumeChange={(event) => {
          setMuted(event.currentTarget.muted);
          setVolume(event.currentTarget.volume);
        }}
        className={`block w-full h-auto ${videoClassName}`}
      />
      {!playing && (
        <div className="pointer-events-none absolute inset-0 flex items-center justify-center text-white drop-shadow-lg">
          <Play className="h-14 w-14 fill-current" aria-hidden="true" />
        </div>
      )}
      <div
        className={`pointer-events-none absolute inset-x-0 bottom-0 flex flex-col gap-1.5 bg-gradient-to-t from-black/90 via-black/65 to-transparent px-2 pb-2 pt-4 text-white transition-opacity duration-300 sm:gap-2 sm:px-3 sm:pb-3 ${!playing || controlsVisible ? 'opacity-100' : 'opacity-0'}`}
      >
        <input
          type="range"
          aria-label="Seek video"
          onClick={(event) => event.stopPropagation()}
          min="0"
          max={duration || 0}
          step="0.1"
          value={Math.min(currentTime, duration || 0)}
          onChange={(event) => {
            const nextTime = Number(event.target.value);
            if (videoRef.current) videoRef.current.currentTime = nextTime;
            setCurrentTime(nextTime);
          }}
          className={`w-full min-w-0 accent-white ${controlChildrenClass}`}
        />
        <div
          className={`flex min-w-0 items-center gap-1.5 sm:gap-2 ${controlChildrenClass}`}
          onClick={(event) => event.stopPropagation()}
        >
          <button
            type="button"
            aria-label={playing ? 'Pause video' : 'Play video'}
            onClick={togglePlayback}
            className="shrink-0 rounded p-1 hover:bg-white/15"
          >
            {playing ? <Pause className="h-5 w-5" /> : <Play className="h-5 w-5" />}
          </button>
          <button
            type="button"
            aria-label="Back 10 seconds"
            onClick={() => seekBy(-10)}
            className="shrink-0 rounded p-1 hover:bg-white/15"
          >
            <RotateCcw className="h-4 w-4" />
          </button>
          <button
            type="button"
            aria-label="Forward 10 seconds"
            onClick={() => seekBy(10)}
            className="shrink-0 rounded p-1 hover:bg-white/15"
          >
            <RotateCw className="h-4 w-4" />
          </button>
          <div className="min-w-0 flex-1" />
          {!compact && (
            <span className="shrink-0 whitespace-nowrap text-[10px] font-medium tabular-nums sm:text-xs">
              {formatTime(currentTime)} / {formatTime(duration)}
            </span>
          )}
          <button
            type="button"
            aria-label={muted ? 'Unmute video' : 'Mute video'}
            onClick={toggleMute}
            className="shrink-0 rounded p-1 hover:bg-white/15"
          >
            {muted ? <VolumeX className="h-4 w-4" /> : <Volume2 className="h-4 w-4" />}
          </button>
          {!compact && wrapperWidth >= 400 && (
            <input
              type="range"
              aria-label="Volume"
              min="0"
              max="1"
              step="0.05"
              value={muted ? 0 : volume}
              onChange={(event) => setVideoVolume(event.target.value)}
              className="hidden w-16 accent-white sm:block"
            />
          )}
        </div>
      </div>
    </div>
  );
}
