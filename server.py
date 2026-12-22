#!/usr/bin/env python3
"""
블로그 업로드 웹서버
실행: python3 server.py
브라우저: http://localhost:5555
"""

import base64
import glob
import os
import re
import sys
import tempfile
from datetime import datetime
from flask import Flask, Response, jsonify, request, send_file, send_from_directory

# new_post.py 와 같은 폴더에 있어야 함
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from new_post import CATEGORIES, create_post, is_thumb
from thumb import make_thumb

app = Flask(__name__)
REPO_ROOT   = os.path.dirname(os.path.abspath(__file__))
PHOTO_DIR   = os.path.realpath(os.path.join(REPO_ROOT, 'photo'))
DOWNLOADS   = os.path.expanduser('~/Downloads')
IMAGE_EXTS  = {'jpg', 'jpeg', 'png', 'gif', 'webp', 'PNG', 'JPG', 'JPEG'}


# ─── 라우트 ────────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return send_from_directory(REPO_ROOT, 'uploader.html')


@app.route('/api/images')
def list_images():
    """Downloads 폴더의 최근 이미지 60개"""
    files = []
    for ext in IMAGE_EXTS:
        files += glob.glob(os.path.join(DOWNLOADS, f'*.{ext}'))
    files.sort(key=os.path.getmtime, reverse=True)
    return jsonify([os.path.basename(f) for f in files[:60]])


@app.route('/dl/<path:filename>')
def serve_download(filename):
    """Downloads 폴더의 파일을 썸네일로 제공"""
    safe = os.path.basename(filename)
    path = os.path.join(DOWNLOADS, safe)
    if not os.path.exists(path):
        return '', 404
    return send_file(path)


@app.route('/api/thumb', methods=['POST'])
def api_thumb():
    """Downloads 이미지 → Claude 가 주요 부분을 골라 만든 1:1 테두리 썸네일 (미리보기 PNG)"""
    path = os.path.join(DOWNLOADS, os.path.basename(request.get_json()['file']))
    if not os.path.isfile(path):
        return jsonify({'error': '파일 없음'}), 404
    try:
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, 'thumb.png')
            make_thumb(path, out)
            with open(out, 'rb') as f:
                return Response(f.read(), mimetype='image/png')
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@app.route('/api/browse')
def browse_photo():
    """photo/ 아래 폴더 탐색 (첨부파일 선택용). photo 밖으로는 못 나감"""
    rel = request.args.get('path', '').strip('/')
    target = os.path.realpath(os.path.join(PHOTO_DIR, rel))
    if target != PHOTO_DIR and not target.startswith(PHOTO_DIR + os.sep):
        return jsonify({'error': '허용되지 않은 경로'}), 400
    if not os.path.isdir(target):
        return jsonify({'error': '폴더 없음'}), 404
    names = sorted((n for n in os.listdir(target) if not n.startswith('.')), key=str.lower)
    return jsonify({
        'path': '' if target == PHOTO_DIR else os.path.relpath(target, PHOTO_DIR),
        'dirs':  [n for n in names if os.path.isdir(os.path.join(target, n))],
        'files': [n for n in names if os.path.isfile(os.path.join(target, n))],
    })


@app.route('/api/create', methods=['POST'])
def api_create():
    data = request.get_json()
    try:
        # git lock 파일 자동 정리
        lock = os.path.join(REPO_ROOT, '.git', 'index.lock')
        if os.path.exists(lock):
            os.remove(lock)

        date = datetime.strptime(data['date'], '%Y-%m-%d') if data.get('date') else None
        files = list(data.get('files', []))

        # /api/thumb 로 만든 1:1 테두리 썸네일 → photo/ 에 저장
        # 파일명이 'thumb'으로 끝나므로 new_post.process_files 가 preview 로 잡음
        thumb = data.get('thumb_data') or ''
        if thumb:
            prefix = 'data:image/jpeg;base64,'
            if not thumb.startswith(prefix):
                raise ValueError('썸네일 형식 오류')
            safe_slug = re.sub(r'[^\w-]', '', data['slug']) or 'post'
            name = f"{(date or datetime.now()).strftime('%y%m%d')}_{safe_slug}_thumb.jpg"
            with open(os.path.join(PHOTO_DIR, name), 'wb') as f:
                f.write(base64.b64decode(thumb[len(prefix):]))
            files = [fn for fn in files if not is_thumb(fn)] + [name]

        create_post(
            title=data['title'].strip(),
            category=data['category'],
            slug=data['slug'].strip(),
            filenames=files,
            content=data.get('content', '').strip(),
            links=data.get('links', []),
            date=date,
            no_push=data.get('no_push', False),
        )
        return jsonify({'ok': True})
    except RuntimeError as e:
        return jsonify({'ok': False, 'error': str(e)})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)})


# ─── 실행 ──────────────────────────────────────────────────────────────────────

if __name__ == '__main__':
    port = 5555
    print(f'\n  블로그 업로더 실행 중')
    print(f'  → http://localhost:{port}\n')
    app.run(debug=False, port=port)
