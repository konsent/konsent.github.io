#!/usr/bin/env python3
"""
블로그 글 만들기: 이미지 정리 → PDF 자료실 업로드 → 글 작성 → 커밋/푸시
웹 업로더(server.py)가 쓰고, 터미널에서 직접 실행할 수도 있다.

  python3 new_post.py --title "제목" --category short --slug my-post \
                      --files img1.jpg img2.jpg my_thumb.jpg rulebook.pdf \
                      [--content "내용"] [--date 2026-04-11] [--no-push]

  - 이름이 thumb 으로 끝나는 이미지는 썸네일, 나머지 이미지는 적은 순서대로 본문에 들어간다
  - 이미지가 아닌 파일은 다운로드 링크가 된다 (html 은 블로그에, 나머지는 GitHub 자료실에)
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from datetime import datetime

REPO_ROOT  = os.path.dirname(os.path.abspath(__file__))
GH_REPO    = 'konsent/konsent.github.io'
RELEASE    = 'rulebooks'        # GitHub Releases 자료실 태그
SITE       = 'https://konsent.github.io'
CATEGORIES = {'short': '단편', 'long': '장편', 'rules': '규칙서 번역', 'aar': 'AAR'}   # 폴더 = 플래그 = 키
IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.heic'}
BODY_W, THUMB_W = 1600, 1000


# ── 헬퍼 ──────────────────────────────────────────────────────────────────────
def run(cmd, **kw):
    r = subprocess.run(cmd, capture_output=True, text=True, stdin=subprocess.DEVNULL, **kw)
    if r.returncode != 0:
        raise RuntimeError(f'{" ".join(str(c) for c in cmd[:3])} 실패: {(r.stderr or r.stdout).strip()[-400:]}')
    return r.stdout.strip()


def git(*args):
    return run(['git', '--literal-pathspecs', *args], cwd=REPO_ROOT)


def is_image(name):
    return os.path.splitext(name)[1].lower() in IMAGE_EXTS


def is_thumb(name):
    """확장자를 뺀 이름이 thumb 으로 끝나면 썸네일 (예: 260404_small_thumb.jpg)"""
    return os.path.splitext(name)[0].lower().endswith('thumb')


def asset_name(name, fallback='file'):
    """자료실에 올릴 이름. GitHub 가 한글과 공백을 망가뜨려서 영문/숫자만 남긴다"""
    stem, ext = os.path.splitext(name)
    stem = re.sub(r'[^A-Za-z0-9.]+', '_', stem).strip('_.')
    if not re.search(r'[A-Za-z]{2}', stem):
        stem = '_'.join(x for x in (fallback, stem) if x)
    return stem + re.sub(r'[^A-Za-z0-9.]', '', ext).lower()


def shrink(src, dst, width):
    """화면 크기에 맞춰 줄인 사본을 만든다. 줄여도 이득이 없으면 그대로 복사"""
    ext = os.path.splitext(dst)[1].lower()
    shutil.copyfile(src, dst)
    if ext not in ('.jpg', '.jpeg', '.png'):
        return
    m = re.search(r'pixelWidth: (\d+)', run(['sips', '-g', 'pixelWidth', src]))
    if not m:
        raise RuntimeError(f'이미지를 읽을 수 없음: {os.path.basename(src)}')
    cmd = ['sips']
    if int(m[1]) > width:
        cmd += ['--resampleWidth', str(width)]
    if ext != '.png':
        cmd += ['-s', 'format', 'jpeg', '-s', 'formatOptions', '82']
    if len(cmd) == 1:
        return
    with tempfile.TemporaryDirectory() as tmp:
        small = os.path.join(tmp, 'small' + ext)
        run([*cmd, src, '--out', small])
        if os.path.getsize(small) < os.path.getsize(src) * 0.85:
            shutil.copyfile(small, dst)


# ── 자료실 (GitHub Releases) ──────────────────────────────────────────────────
def upload_asset(path, name):
    """자료실에 올리고 주소를 돌려준다. 같은 파일이 이미 있으면 그대로 쓰고, 이름만 같으면 거부"""
    assets = json.loads(run(['gh', 'release', 'view', RELEASE, '-R', GH_REPO, '--json', 'assets']))['assets']
    old = next((a for a in assets if a['name'].lower() == name.lower()), None)
    if old:
        with open(path, 'rb') as f:
            digest = 'sha256:' + hashlib.file_digest(f, 'sha256').hexdigest()
        if old.get('digest') != digest:
            raise RuntimeError(f'자료실에 이름이 같은 다른 파일이 있음: {name} (v1.1 처럼 이름을 바꿔 주세요)')
        return old['url']
    with tempfile.TemporaryDirectory() as tmp:
        named = os.path.join(tmp, name)
        os.symlink(os.path.abspath(path), named)
        run(['gh', 'release', 'upload', RELEASE, named, '-R', GH_REPO])
    return f'https://github.com/{GH_REPO}/releases/download/{RELEASE}/{name}'


# ── 글 만들기 ─────────────────────────────────────────────────────────────────
def render(title, category, date, preview, images, content, links):
    flags = ['rules', 'aar', 'short', 'long'] if category == 'aar' else [category]
    head = ['---', 'layout: post', f'title: {json.dumps(title, ensure_ascii=False)}',
            f'date: {date:%Y-%m-%d} 00:00:00', f'preview: {preview}', 'published: true',
            *(f'{f}: ' + ('"on"' if f == category else 'null') for f in flags), '---']
    blocks = ['\n'.join(f'<img src="{u}" width="1000" loading="lazy">' for u in images),
              content.strip(),
              '\n'.join(f'- [{l["name"]}]({l["url"]})' for l in links)]
    return '\n'.join(head) + '\n\n' + '\n\n'.join(b for b in blocks if b) + '\n'


def push():
    # 이미지가 많으면 기본 버퍼로는 연결이 끊긴다
    git('-c', 'http.postBuffer=629145600', 'push')


def create_post(title, category, slug, images=(), thumb=None, files=(), links=(), content='',
                date=None, no_push=False, log=print):
    """
    images: 본문 이미지 경로 (순서대로)      thumb: 썸네일 경로
    files:  [{'path', 'name'(자료실 이름), 'label'(링크 이름)}]
    links:  [{'name', 'url'}]
    """
    date = date or datetime.now()
    title, content = ' '.join(title.split()), content.replace('\r\n', '\n')
    if not title:
        raise ValueError('제목이 비어 있음')
    if category not in CATEGORIES:
        raise ValueError(f'없는 카테고리: {category}')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]*', slug):
        raise ValueError('글 주소는 영문, 숫자, -, _ 만 쓸 수 있음')
    if not (images or files or links or content.strip()):
        raise ValueError('내용이 비어 있음')

    post = f'_posts/{category}/{date:%Y-%m-%d}-{slug}.markdown'
    stem = f'{date:%y%m%d}_{slug}'
    same = [f for f in os.listdir(os.path.join(REPO_ROOT, 'photo')) if re.match(re.escape(stem) + r'(\d+|_thumb)\.', f)]
    dup = [c for c in CATEGORIES if os.path.exists(os.path.join(REPO_ROOT, f'_posts/{c}/{date:%Y-%m-%d}-{slug}.markdown'))]
    if dup or same:
        raise RuntimeError(f'같은 날짜에 같은 주소({slug})를 쓴 글이나 이미지가 이미 있음')

    made = []                                    # 이번에 만든 파일. 실패하면 이것만 지운다
    def add(rel, src, width=None):
        dst = os.path.join(REPO_ROOT, rel)
        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if os.path.exists(dst):
            raise RuntimeError(f'이미 있는 파일: {rel}')
        made.append(rel)
        shrink(src, dst, width) if width else shutil.copyfile(src, dst)
        return '/' + urllib.parse.quote(rel)

    committed = False
    try:
        if images or thumb:
            log('이미지 정리')
        ext = lambda p: os.path.splitext(p)[1].lower()
        urls = [add(f'photo/{stem}{i}{ext(p)}', p, BODY_W) for i, p in enumerate(images, 1)]
        preview = add(f'photo/{stem}_thumb{ext(thumb)}', thumb, THUMB_W) if thumb else (urls or [''])[0]

        attached = []
        for f in files:
            name = asset_name(f['name'], slug)
            if ext(name) in ('.html', '.htm'):   # 브라우저에서 바로 열려야 하는 참조표
                url = add(f'photo/{stem}/{name}', f['path'])
            else:
                log(f'자료실에 올리는 중: {name}')
                url = upload_asset(f['path'], name)
            attached.append({'name': f.get('label') or name, 'url': url})

        log('글 저장')
        made.append(post)
        os.makedirs(os.path.dirname(os.path.join(REPO_ROOT, post)), exist_ok=True)
        with open(os.path.join(REPO_ROOT, post), 'w', encoding='utf-8') as f:
            f.write(render(title, category, date, preview, urls, content, [*attached, *links]))
        git('add', '--', *made)
        git('commit', '-q', '-m', f'post: {title}', '--', *made)
        committed = True
    finally:
        if not committed:
            subprocess.run(['git', '--literal-pathspecs', 'reset', '-q', '--', *made], cwd=REPO_ROOT, capture_output=True)
            for rel in made:
                if os.path.exists(os.path.join(REPO_ROOT, rel)):
                    os.remove(os.path.join(REPO_ROOT, rel))

    result = {'url': f'{SITE}/{date:%Y/%m/%d}/{slug}/', 'sha': git('rev-parse', 'HEAD'), 'pushed': False}
    if not no_push:
        log('블로그로 보내는 중')
        try:
            push()
            result['pushed'] = True
        except RuntimeError as e:                # 글은 커밋됐으니 다시 보내기만 하면 된다
            result['push_error'] = str(e)
    return result


# ── 터미널 실행 ───────────────────────────────────────────────────────────────
def main():
    ap = argparse.ArgumentParser(description='블로그 글 만들기')
    ap.add_argument('--title', required=True)
    ap.add_argument('--category', required=True, choices=CATEGORIES)
    ap.add_argument('--slug', required=True, help='글 주소 (영문)')
    ap.add_argument('--files', nargs='+', default=[], help='이미지, PDF 등. 이름만 쓰면 Downloads 에서 찾음')
    ap.add_argument('--downloads-dir', default='~/Downloads')
    ap.add_argument('--content', default='')
    ap.add_argument('--date', type=lambda s: datetime.strptime(s, '%Y-%m-%d'))
    ap.add_argument('--no-push', action='store_true')
    a = ap.parse_args()
    paths = [os.path.join(os.path.expanduser(a.downloads_dir), f) for f in a.files]
    for p in paths:
        if not os.path.isfile(p):
            ap.error(f'파일 없음: {p}')
        if p.lower().endswith('.heic'):
            ap.error('HEIC 는 웹 업로더를 쓰거나 JPG 로 바꿔 주세요')
    imgs = [p for p in paths if is_image(p)]
    print(create_post(
        a.title, a.category, a.slug, content=a.content, date=a.date, no_push=a.no_push,
        images=[p for p in imgs if not is_thumb(p)], thumb=next((p for p in imgs if is_thumb(p)), None),
        files=[{'path': p, 'name': os.path.basename(p), 'label': os.path.splitext(os.path.basename(p))[0]}
               for p in paths if not is_image(p)]))


if __name__ == '__main__':
    main()
