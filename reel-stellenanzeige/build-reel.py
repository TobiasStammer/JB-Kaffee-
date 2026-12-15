"""Baut das Instagram-Reel (1080x1920, MP4) aus reel.html. Aufruf: python build-reel.py [seite.html] [ausgabe.mp4]"""
import subprocess, pathlib, sys, imageio_ffmpeg

here = pathlib.Path(__file__).parent.resolve()
edge = r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe'
ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
page = sys.argv[1] if len(sys.argv) > 1 else 'reel.html'
mp4 = sys.argv[2] if len(sys.argv) > 2 else 'stellenanzeige-reel.mp4'
frames = here / 'frames'
frames.mkdir(exist_ok=True)

# (Szene-Hash, Dauer in Sekunden)
seq = [('t', 3.4),
       ('a-1', 1.5), ('a-2', 1.5), ('a-3', 2.4),
       ('b-1', 1.3), ('b-2', 1.3), ('b-3', 1.3), ('b-4', 2.2),
       ('p-1', 1.4), ('p-2', 1.4), ('p-3', 2.2),
       ('c', 4.2)]

files = []
for i, (h, d) in enumerate(seq):
    out = frames / f'{i:02d}.png'
    subprocess.run([edge, '--headless', '--disable-gpu', '--hide-scrollbars', '--window-size=1080,1920',
                    '--force-device-scale-factor=1', '--virtual-time-budget=4000',
                    f'--screenshot={out}', (here / page).as_uri() + '#' + h],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    files.append((out, d))

xf = 0.35  # Ueberblendung
cmd = [ffmpeg, '-y']
for f, d in files:
    cmd += ['-loop', '1', '-framerate', '30', '-t', f'{d + xf:.2f}', '-i', str(f)]
filt, last, t = [], '[0:v]', 0.0
for i in range(1, len(files)):
    t += files[i - 1][1]
    out = f'[x{i}]'
    filt.append(f'{last}[{i}:v]xfade=transition=fade:duration={xf}:offset={t:.2f}{out}')
    last = out
cmd += ['-filter_complex', ';'.join(filt), '-map', last, '-c:v', 'libx264', '-profile:v', 'high', '-pix_fmt', 'yuv420p',
        '-crf', '18', '-r', '30', '-movflags', '+faststart', '-an', str(here / mp4)]
subprocess.run(cmd, check=True)
print('fertig', here / mp4)
