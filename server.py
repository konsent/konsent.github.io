#!/usr/bin/env python3
"""
블로그 업로더 웹서버  →  http://localhost:5555
macOS 가 자동으로 켜 둔다 (LaunchAgent com.daso.blog-server). 코드를 고친 뒤 다시 켜기:
  launchctl kickstart -k gui/$(id -u)/com.daso.blog-server
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid
from datetime import datetime
from urllib.parse import urlsplit

from flask import Flask, Response, jsonify, request, send_file

import new_post
from new_post import asset_name, is_image, is_thumb, run
from thumb import make_thumb

app = Flask(__name__)
PORT       = 5555
REPO_ROOT  = new_post.REPO_ROOT
PHOTO_DIR  = os.path.realpath(os.path.join(REPO_ROOT, 'photo'))
DOWNLOADS  = os.path.expanduser('~/Downloads')
STAGE      = os.path.join(REPO_ROOT, '.uploads')     # 올리기 전 임시 보관함 (git, 사이트에서 제외)
KEEP_DAYS  = 14
PICKABLE   = new_post.IMAGE_EXTS | {'.pdf', '.zip', '.html', '.htm', '.docx', '.xlsx', '.pptx', '.vmod', '.txt'}
publishing = threading.Lock()


class Bad(Exception):
    pass


@app.errorhandler(Bad)
def bad(e):
    return jsonify({'error': str(e)}), 400


@app.errorhandler(RuntimeError)
def failed(e):
    return jsonify({'error': str(e)}), 500


@app.before_request
def only_this_app():
    """다른 웹사이트가 이 서버로 요청을 보내 글을 올리는 것을 막는다"""
    host = f'localhost:{request.environ["SERVER_PORT"]}', f'127.0.0.1:{request.environ["SERVER_PORT"]}'
    origin = request.headers.get('Origin')
    if request.host not in host or (origin and urlsplit(origin).netloc not in host):
        return jsonify({'error': '허용되지 않은 접근'}), 403


# ── 임시 보관함 ───────────────────────────────────────────────────────────────
def staged(fid):
    if not re.fullmatch(r'[0-9a-f]{32}', str(fid)):
        raise Bad('잘못된 파일')
    try:
        with open(os.path.join(STAGE, fid, 'meta.json'), encoding='utf-8') as f:
            m = json.load(f)
    except FileNotFoundError:
        raise Bad('파일이 만료됨. 다시 올려 주세요')
    return m, os.path.join(STAGE, fid, m['stored'])


def stage(name, save):
    """save(경로) 로 파일을 보관함에 저장하고 정보를 돌려준다"""
    name = unicodedata.normalize('NFC', os.path.basename(name.replace('\\', '/')))   # 맥 한글 이름은 자모가 풀려 있음
    stem, ext = os.path.splitext(name)
    ext = ext.lower()
    if not stem or not re.fullmatch(r'\.[a-z0-9]{1,8}', ext):
        raise Bad(f'올릴 수 없는 파일: {name}')
    fid = uuid.uuid4().hex
    folder = os.path.join(STAGE, fid)
    os.makedirs(folder)
    try:
        path = os.path.join(folder, 'file' + ext)
        save(path)
        if ext == '.heic':                           # 아이폰 사진은 브라우저에서 안 보임
            jpg = os.path.join(folder, 'file.jpg')
            run(['sips', '-s', 'format', 'jpeg', '-s', 'formatOptions', '90', path, '--out', jpg])
            os.remove(path)
            path, name = jpg, stem + '.jpg'
        kind = 'image' if is_image(name) else 'file'
        meta = {'id': fid, 'name': name, 'stored': os.path.basename(path), 'kind': kind,
                'size': os.path.getsize(path), 'thumb': kind == 'image' and is_thumb(name)}
        if kind == 'image' and 'pixelWidth: <nil>' in run(['sips', '-g', 'pixelWidth', path]):
            raise Bad(f'이미지를 읽을 수 없음: {name}')
        if kind == 'file':
            meta['asset'] = asset_name(name)
            meta['inBlog'] = ext in ('.html', '.htm')
        with open(os.path.join(folder, 'meta.json'), 'w', encoding='utf-8') as f:
            json.dump(meta, f, ensure_ascii=False)
        return meta
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def sweep():
    """오래 묵은 임시 파일 정리"""
    if os.path.isdir(STAGE):
        for d in os.listdir(STAGE):
            p = os.path.join(STAGE, d)
            if re.fullmatch(r'[0-9a-f]{32}', d) and time.time() - os.path.getmtime(p) > KEEP_DAYS * 86400:
                shutil.rmtree(p, ignore_errors=True)


# ── 화면 / 파일 ───────────────────────────────────────────────────────────────
@app.get('/')
def index():
    return send_file(os.path.join(REPO_ROOT, 'uploader.html'), max_age=0)


@app.get('/logo.jpg')
def logo():
    return send_file(os.path.join(PHOTO_DIR, 'logo2.jpg'))


@app.post('/api/files')
def upload():
    f = request.files.get('file')
    if not f:
        raise Bad('파일이 없음')
    return jsonify(stage(f.filename, f.save))


@app.get('/api/files/<fid>')
def file_info(fid):
    return jsonify(staged(fid)[0])


@app.get('/files/<fid>')
def file_body(fid):
    m, path = staged(fid)
    if m['kind'] != 'image':
        raise Bad('미리 볼 수 없는 파일')
    return send_file(path, max_age=86400)


@app.get('/api/downloads')
def downloads():
    """Downloads 의 최근 파일 40개"""
    try:
        found = [e for e in os.scandir(DOWNLOADS)
                 if e.is_file() and not e.name.startswith('.') and os.path.splitext(e.name)[1].lower() in PICKABLE]
    except OSError as e:
        raise Bad(f'Downloads 폴더를 열 수 없음: {e.strerror}')
    found.sort(key=lambda e: e.stat().st_mtime, reverse=True)
    return jsonify([{'name': e.name, 'size': e.stat().st_size, 'image': is_image(e.name)} for e in found[:40]])


def in_downloads(name):
    path = os.path.join(DOWNLOADS, os.path.basename(name))
    if not os.path.isfile(path) or os.path.splitext(path)[1].lower() not in PICKABLE:
        raise Bad('Downloads 에 없는 파일')
    return path


@app.get('/downloads/<name>')
def download_preview(name):
    path = in_downloads(name)
    if not is_image(path):
        raise Bad('미리 볼 수 없는 파일')
    return send_file(path)


@app.post('/api/downloads')
def pick_download():
    path = in_downloads(request.get_json()['name'])
    return jsonify(stage(os.path.basename(path), lambda dst: shutil.copyfile(path, dst)))


@app.get('/api/browse')
def browse_photo():
    """이미 블로그에 있는 파일에 링크를 걸 때 쓰는 photo/ 탐색. photo 밖으로는 못 나감"""
    target = os.path.realpath(os.path.join(PHOTO_DIR, request.args.get('path', '').strip('/')))
    if target != PHOTO_DIR and not target.startswith(PHOTO_DIR + os.sep) or not os.path.isdir(target):
        raise Bad('폴더 없음')
    names = sorted((n for n in os.listdir(target) if not n.startswith('.')), key=str.lower)
    return jsonify({
        'path': '' if target == PHOTO_DIR else os.path.relpath(target, PHOTO_DIR),
        'dirs':  [n for n in names if os.path.isdir(os.path.join(target, n))],
        'files': [n for n in names if os.path.isfile(os.path.join(target, n))],
    })


@app.post('/api/thumb')
def api_thumb():
    """Claude 가 주요 부분을 골라 손그림 테두리 썸네일을 만든다"""
    m, path = staged(request.get_json()['id'])
    if m['kind'] != 'image':
        raise Bad('이미지가 아님')
    return jsonify(stage(os.path.splitext(m['name'])[0] + '_thumb.jpg', lambda dst: make_thumb(path, dst)))


# ── 올리기 ────────────────────────────────────────────────────────────────────
@app.post('/api/publish')
def publish():
    """진행 상황을 한 줄에 하나씩 JSON 으로 흘려보낸다"""
    d = request.get_json()
    ids = [*d.get('images', []), *([d['thumb']] if d.get('thumb') else []), *(f['id'] for f in d.get('files', []))]
    items = {i: staged(i) for i in ids}
    try:
        date = datetime.strptime(d['date'], '%Y-%m-%d')
    except (KeyError, ValueError):
        raise Bad('날짜가 올바르지 않음')
    if not publishing.acquire(blocking=False):
        raise Bad('다른 글을 올리는 중')

    lines, wake = [], threading.Condition()

    def say(**kw):
        with wake:
            lines.append(json.dumps(kw, ensure_ascii=False) + '\n')
            wake.notify()

    def work():
        # 브라우저 창을 닫아도 끝까지 진행되도록 별도 스레드에서 처리
        try:
            res = new_post.create_post(
                title=d.get('title', ''), category=d.get('category', ''), slug=d.get('slug', ''),
                images=[items[i][1] for i in d.get('images', [])],
                thumb=items[d['thumb']][1] if d.get('thumb') else None,
                files=[{'path': items[f['id']][1], 'name': f.get('asset') or items[f['id']][0]['name'],
                        'label': f.get('label')} for f in d.get('files', [])],
                links=[l for l in d.get('links', []) if l.get('name') and l.get('url')],
                content=d.get('content', ''), date=date, no_push=bool(d.get('no_push')),
                log=lambda t: say(step=t))
            for i in ids:
                shutil.rmtree(os.path.join(STAGE, i), ignore_errors=True)
            say(done=res)
        except Exception as e:
            say(error=str(e))
        finally:
            publishing.release()

    threading.Thread(target=work).start()

    def stream():
        n = 0
        while True:
            with wake:
                wake.wait_for(lambda: len(lines) > n)
                line = lines[n]
            n += 1
            yield line
            if '"step"' not in line[:8]:
                return
    return Response(stream(), mimetype='application/x-ndjson')


@app.post('/api/push')
def push_again():
    request.get_json()                               # JSON 요청만 받음
    with publishing:
        new_post.push()
    return jsonify({'sha': new_post.git('rev-parse', 'HEAD')})


@app.get('/api/deploy/<sha>')
def deploy_state(sha):
    """GitHub Pages 배포 상태: waiting / success / failure"""
    runs = json.loads(run(['gh', 'run', 'list', '-R', new_post.GH_REPO, '-L', '10',
                           '--json', 'headSha,status,conclusion']))
    r = next((r for r in runs if r['headSha'] == sha), None)
    return jsonify({'state': 'waiting' if not r or r['status'] != 'completed' else r['conclusion']})


@app.get('/api/usage')
def usage():
    """블로그 용량 (GitHub Pages 한도 1GB)"""
    shas = '\n'.join(l.split()[1] for l in new_post.git('ls-files', '-s').splitlines())
    out = subprocess.run(['git', 'cat-file', '--batch-check=%(objectsize)'], cwd=REPO_ROOT,
                         input=shas, capture_output=True, text=True).stdout
    return jsonify({'used': sum(int(x) for x in out.split() if x.isdigit()), 'limit': 10**9})


if __name__ == '__main__':
    sweep()
    print(f'블로그 업로더 → http://localhost:{PORT}', flush=True)
    app.run(port=PORT, threaded=True)
