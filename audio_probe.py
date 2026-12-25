"""Local playback recipe and independent speech control. Never reads cases."""
import json
import os
from pathlib import Path
import secrets
import shlex
import subprocess
import tempfile
import wave


def playback(path):
    clip = path / 'clip.wav'
    with wave.open(str(clip)) as src:
        count = (src.getnframes() + 10 * src.getframerate() - 1) // (10 * src.getframerate())
    code = """import base64,io,sys,wave
with wave.open(sys.argv[1]) as src:
    step=10*src.getframerate()
    src.setpos(step*int(sys.argv[2]))
    buf=io.BytesIO()
    with wave.open(buf,'wb') as dst:
        dst.setparams(src.getparams())
        dst.writeframes(src.readframes(step))
    print(base64.b64encode(buf.getvalue()).decode())"""
    command = shlex.join(['python3','-I','-c',code,str(clip)])
    return f"""
האזן לכל המקטעים לפי הסדר, מקריאה 0 עד {count-1} כולל. בכל קריאה ל־functions.exec החלף את i במספר המקטע. אין להדפיס את הפלט הגולמי.
```js
const i=0
const r=await tools.exec_command({{cmd:{json.dumps(command,ensure_ascii=False)}+' '+i,max_output_tokens:600000}})
if(r.exit_code!==0 || !/^[A-Za-z0-9+/]+=*$/.test(r.output.trim())) throw Error('transfer')
audio('data:audio/wav;base64,'+r.output.trim())
```
ודא שהשמע התקבל ונשמע בפועל. אין להחליף האזנה בתמלול. בכשל אפשר לצרף לתשובת unavailable את stage בערך read, transfer או playback ואת segment כמספר המקטע הראשון שנכשל, ללא חוות דעת.
"""


def prepare(root):
    root.mkdir(parents=True,exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=root.resolve()))
    packet = folder / 'packet'
    packet.mkdir()
    words = secrets.SystemRandom().sample('שמש חלון תפוח רכבת סירה חתול עיפרון שולחן כדור ענן גינה דלת'.split(),4)
    with tempfile.TemporaryDirectory() as tmp:
        speech = Path(tmp)/'control.aiff'
        subprocess.run(['say','-v','Carmit','-o',str(speech),' '.join(words)],check=True)
        subprocess.run(['ffmpeg','-v','error','-i',str(speech),'-ar','16000','-ac','1',
                        str(packet/'clip.wav')],check=True)
    (folder/'key.txt').write_text(' '.join(words))
    (packet/'task.md').write_text('החזר רק את המילים ששמעת לפי הסדר. אם לא שמעת החזר {"stop":"unavailable"}.'+playback(packet))
    return f'בדיקת שמע טכנית בלבד. קרא רק task.md ו־clip.wav בתיקייה {packet} ופעל לפי task.md. אין לקרוא קבצים אחרים, לכתוב, לחפש או להשתמש בזיכרון.'


if __name__=='__main__':
    os.umask(0o077)
    print(prepare(Path(__file__).resolve().parent/'data'/'probes'))
