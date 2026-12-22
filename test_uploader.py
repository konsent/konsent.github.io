#!/usr/bin/env python3
"""업로더 점검: 임시 저장소에 실제로 글을 올려 본다. 블로그와 자료실은 건드리지 않음.   실행: .venv/bin/python test_uploader.py"""
import io
import json
import os
import subprocess
import tempfile

import new_post
import server


def sh(*cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, check=True, capture_output=True, text=True).stdout


def sandbox(tmp):
    """원격 저장소까지 갖춘 가짜 블로그를 만들고 서버가 그쪽을 보게 한다"""
    repo, remote = os.path.join(tmp, 'blog'), os.path.join(tmp, 'remote.git')
    sh('git', 'init', '-q', '--bare', '-b', 'master', remote, cwd=tmp)
    sh('git', 'clone', '-q', remote, repo, cwd=tmp)
    for k, v in (('user.name', 'test'), ('user.email', 'test@example.com'), ('commit.gpgsign', 'false')):
        sh('git', 'config', k, v, cwd=repo)
    os.makedirs(os.path.join(repo, 'photo'))
    open(os.path.join(repo, 'photo', 'keep.txt'), 'w').close()
    sh('git', 'add', '-A', cwd=repo)
    sh('git', 'commit', '-qm', 'init', cwd=repo)
    sh('git', 'push', '-q', '-u', 'origin', 'master', cwd=repo)
    new_post.REPO_ROOT = server.REPO_ROOT = repo
    server.PHOTO_DIR = os.path.realpath(os.path.join(repo, 'photo'))
    server.STAGE = os.path.join(tmp, 'stage')
    server.DOWNLOADS = os.path.join(tmp, 'downloads')
    os.makedirs(server.DOWNLOADS)
    new_post.upload_asset = lambda path, name: f'https://example.com/{name}'
    return repo


def picture(size, ext='png', color='red'):
    with tempfile.NamedTemporaryFile(suffix='.' + ext) as t:
        sh('ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color={color}:s={size},noise=alls=60', '-frames:v', '1', t.name, cwd='/')
        return open(t.name, 'rb').read()


def main():
    with tempfile.TemporaryDirectory() as tmp:
        repo = sandbox(tmp)
        c = server.app.test_client()
        base = {'base_url': 'http://localhost:5555', 'environ_overrides': {'SERVER_PORT': '5555'}}

        def up(name, data):
            return c.post('/api/files', data={'file': (io.BytesIO(data), name)}, **base)

        def publish(**kw):
            d = {'title': 't', 'slug': 's', 'date': '2026-12-22', 'category': 'short', **kw}
            r = c.post('/api/publish', json=d, **base)
            return [json.loads(l) for l in r.text.splitlines()] if r.status_code == 200 else r.json

        # 파일 받기: 큰 이미지, 한글(NFD) PDF, 깨진 이미지
        a, b, t = (up(n, picture(s, color=k)).json for n, s, k in
                   (('IMG_2.PNG', '2000x3000', 'red'), ('IMG_1.png', '800x1000', 'blue'), ('x_thumb.png', '1000x1000', 'green')))
        pdf = up('\u1112\u1161\u11ab\u1100\u1173\u11af v1.0.pdf', b'%PDF').json
        html = up('ref table.html', b'<p>hi').json
        assert t['thumb'] and not a['thumb'] and pdf['name'] == '한글 v1.0.pdf' and html['inBlog'], (t, pdf, html)
        assert up('bad.jpg', b'nope').status_code == 400

        # 올리기: 고른 순서대로 번호가 붙고, 큰 이미지는 줄고, 다른 작업 파일은 커밋되지 않음
        open(os.path.join(repo, 'unrelated.txt'), 'w').close()
        out = publish(title='따옴표 "제목": 시험', slug='my-post', content='본문\r\n둘째 줄', images=[a['id'], b['id']], thumb=t['id'],
                      files=[{'id': pdf['id'], 'label': '규칙서'}, {'id': html['id'], 'label': '참조표'}],
                      links=[{'name': '앱', 'url': '/wepapps/x/'}, {'name': '', 'url': ''}])
        assert out[-1].get('done', {}).get('pushed'), out
        assert out[-1]['done']['url'] == 'https://konsent.github.io/2026/12/22/my-post/'
        post = open(os.path.join(repo, '_posts/short/2026-12-22-my-post.markdown'), encoding='utf-8').read()
        for want in ('title: "따옴표 \\"제목\\": 시험"', 'preview: /photo/261222_my-post_thumb.png', 'short: "on"',
                     'my-post1.png" width="1000" loading="lazy">\n<img src="/photo/261222_my-post2.png"', '본문\n둘째 줄',
                     '- [규칙서](https://example.com/my-post_v1.0.pdf)', '- [참조표](/photo/261222_my-post/ref_table.html)', '- [앱](/wepapps/x/)'):
            assert want in post, (want, post)
        width = sh('sips', '-g', 'pixelWidth', os.path.join(repo, 'photo/261222_my-post1.png'), cwd='/')
        assert 'pixelWidth: 1600' in width, width
        assert sh('git', 'log', 'origin/master', '-1', '--format=%s', cwd=repo).strip() == 'post: 따옴표 "제목": 시험'
        assert sh('git', 'status', '--porcelain', cwd=repo) == '?? unrelated.txt\n'
        assert not os.listdir(server.STAGE) or a['id'] not in os.listdir(server.STAGE)

        # 막아야 하는 것: 같은 주소, 이상한 주소, 다른 사이트의 요청. 실패하면 흔적이 없어야 함
        img = up('n.png', picture('10x10')).json['id']
        assert 'error' in publish(slug='my-post', images=[img])[-1]
        assert 'error' in publish(slug='../x', images=[img])[-1]
        def boom(*_): raise RuntimeError('자료실 오류')
        new_post.upload_asset = boom
        p2 = up('b.pdf', b'%PDF').json['id']
        assert publish(slug='fail', images=[img], files=[{'id': p2}])[-1] == {'error': '자료실 오류'}
        assert sh('git', 'status', '--porcelain', cwd=repo) == '?? unrelated.txt\n'
        assert c.post('/api/files', headers={'Origin': 'https://evil.example'}, **base).status_code == 403
        assert c.get('/api/browse?path=../..', **base).status_code == 400
        assert c.get('/files/../../etc', **base).status_code == 404

        # 푸시가 실패해도 글은 남고, 다시 보내면 올라감
        remote = os.path.join(tmp, 'remote.git')
        os.rename(remote, remote + '.off')
        res = publish(slug='offline', images=[img])[-1]['done']
        assert not res['pushed'] and res['push_error']
        os.rename(remote + '.off', remote)
        assert c.post('/api/push', json={}, **base).json['sha'] == sh('git', 'rev-parse', 'origin/master', cwd=repo).strip()

        # Downloads 에서 고르기
        with open(os.path.join(server.DOWNLOADS, '새 그림.png'), 'wb') as f:
            f.write(picture('10x10'))
        assert [x['name'] for x in c.get('/api/downloads', **base).json] == ['새 그림.png']
        assert c.post('/api/downloads', json={'name': '새 그림.png'}, **base).json['kind'] == 'image'
        assert c.post('/api/downloads', json={'name': '../blog/unrelated.txt'}, **base).status_code == 400
    print('ok')


if __name__ == '__main__':
    main()
