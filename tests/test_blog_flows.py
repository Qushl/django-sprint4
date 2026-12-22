import re
from datetime import timedelta
from email import policy
from email.parser import BytesParser

import pytest
from django.test import Client
from django.utils import timezone

from blog.models import Comment, Post, User


pytestmark = pytest.mark.django_db


@pytest.mark.parametrize('hidden', ('post', 'category', 'future'))
def test_hidden_posts_are_private(
    hidden, post_with_published_location, user_client, another_user_client,
    client,
):
    post = post_with_published_location
    if hidden == 'post':
        post.is_published = False
    elif hidden == 'category':
        post.category.is_published = False
        post.category.save()
    else:
        post.pub_date = timezone.now() + timedelta(days=1)
    post.save()

    profile_url = f'/profile/{post.author.username}/'
    assert post in user_client.get(profile_url).context['page_obj']
    assert user_client.get(f'/posts/{post.pk}/').status_code == 200
    for visitor in (client, another_user_client):
        assert post not in visitor.get(profile_url).context['page_obj']
        assert visitor.get(f'/posts/{post.pk}/').status_code == 404
    response = another_user_client.post(
        f'/posts/{post.pk}/comment/', {'text': 'Скрытый пост'}
    )
    assert response.status_code == 404
    assert not post.comments.exists()


@pytest.mark.parametrize('action', ('edit_comment', 'delete_comment'))
@pytest.mark.parametrize('method', ('get', 'post'))
def test_comment_must_belong_to_url_post(
    action, method, post_with_published_location, user, user_client,
):
    comment = Comment.objects.create(
        post=post_with_published_location, author=user, text='Исходный текст'
    )
    url = f'/posts/{comment.post_id + 1}/{action}/{comment.pk}/'
    response = getattr(user_client, method)(url, {'text': 'Новый текст'})
    assert response.status_code == 404
    comment.refresh_from_db()
    assert comment.text == 'Исходный текст'


def test_delete_pages_only_confirm(
    post_with_published_location, user, user_client,
):
    post = post_with_published_location
    comment = Comment.objects.create(post=post, author=user, text='Комментарий')
    response = user_client.get(f'/posts/{post.pk}/delete/')
    assert response.status_code == 200
    assert post.title in response.content.decode()
    response = user_client.get(
        f'/posts/{post.pk}/delete_comment/{comment.pk}/'
    )
    assert response.status_code == 200
    assert comment.text in response.content.decode()
    assert Post.objects.filter(pk=post.pk).exists()
    assert Comment.objects.filter(pk=comment.pk).exists()


def test_post_author_cannot_be_forged(
    user_client, user, another_user, published_category,
):
    response = user_client.post('/posts/create/', {
        'title': 'Новый пост',
        'text': 'Текст поста',
        'pub_date': timezone.now(),
        'category': published_category.pk,
        'author': another_user.pk,
        'is_published': False,
    })
    assert response.status_code == 302
    assert response.url == f'/profile/{user.username}/'
    post = Post.objects.get(title='Новый пост')
    assert post.author == user
    assert post.is_published


def test_empty_comment_shows_errors(post_with_published_location, user_client):
    post = post_with_published_location
    response = user_client.post(f'/posts/{post.pk}/comment/', {'text': ' '})
    assert response.status_code == 200
    assert response.context['form'].errors
    assert not post.comments.exists()


def test_pagination_second_page(
    many_posts_with_published_locations, user, user_client,
):
    posts = many_posts_with_published_locations
    for url in ('/', f'/profile/{user.username}/',
                f'/category/{posts[0].category.slug}/'):
        first = user_client.get(url).context['page_obj']
        second = user_client.get(url, {'page': 2}).context['page_obj']
        assert len(first) == len(second) == 10
        assert not set(first) & set(second)
        assert set(first) | set(second) == set(posts)
        assert user_client.get(url, {'page': 'abc'}).status_code == 200


def test_comment_order_and_category_count(
    post_with_published_location, user, user_client,
):
    post = post_with_published_location
    newer = Comment.objects.create(post=post, author=user, text='Новый')
    older = Comment.objects.create(post=post, author=user, text='Старый')
    Comment.objects.filter(pk=older.pk).update(
        created_at=timezone.now() - timedelta(days=1)
    )
    response = user_client.get(f'/posts/{post.pk}/')
    assert list(response.context['comments']) == [older, newer]
    response = user_client.get(f'/category/{post.category.slug}/')
    assert response.context['page_obj'][0].comment_count == 2


def test_registration_profile_and_password_change(client):
    password = 'StudentPassword!123'
    response = client.post('/auth/registration/', {
        'username': 'student', 'password1': password, 'password2': password,
    })
    assert response.status_code == 302
    assert response.url == '/auth/login/'
    response = client.post('/auth/login/', {
        'username': 'student', 'password': password,
    })
    assert response.status_code == 302
    user = User.objects.get(username='student')
    assert client.session['_auth_user_id'] == str(user.pk)

    response = client.post('/edit_profile/', {
        'username': 'new_student', 'first_name': 'Иван',
        'last_name': 'Иванов', 'email': 'student@example.com',
        'is_staff': True,
    })
    assert response.url == '/profile/new_student/'
    user.refresh_from_db()
    assert user.get_full_name() == 'Иван Иванов'
    assert user.email == 'student@example.com'
    assert not user.is_staff

    new_password = 'ChangedPassword!456'
    response = client.post('/auth/password_change/', {
        'old_password': password,
        'new_password1': new_password, 'new_password2': new_password,
    })
    assert response.url == '/auth/password_change/done/'
    user.refresh_from_db()
    assert user.check_password(new_password)
    assert client.session['_auth_user_id'] == str(user.pk)
    assert client.get('/auth/logout/').status_code == 405
    assert client.post('/auth/logout/').status_code == 200
    assert '_auth_user_id' not in client.session


def test_password_reset_saves_email_and_changes_password(
    user, client, settings, tmp_path,
):
    settings.EMAIL_BACKEND = 'django.core.mail.backends.filebased.EmailBackend'
    settings.EMAIL_FILE_PATH = tmp_path / 'sent_emails'
    user.email = 'student@example.com'
    user.set_password('StudentPassword!123')
    user.save()
    response = client.post('/auth/password_reset/', {'email': user.email})
    assert response.url == '/auth/password_reset/done/'

    files = list(settings.EMAIL_FILE_PATH.iterdir())
    assert len(files) == 1
    message = BytesParser(policy=policy.default).parsebytes(files[0].read_bytes())
    reset_url = re.search(
        r'http://testserver/auth/reset/\S+/', message.get_content()
    ).group()
    response = client.get(reset_url)
    assert response.status_code == 302
    response = client.post(response.url, {
        'new_password1': 'ResetPassword!789',
        'new_password2': 'ResetPassword!789',
    })
    assert response.url == '/auth/reset/done/'
    user.refresh_from_db()
    assert user.check_password('ResetPassword!789')


def test_csrf_and_server_error_pages(monkeypatch, client):
    csrf_client = Client(enforce_csrf_checks=True)
    response = csrf_client.post('/auth/registration/', {})
    assert response.status_code == 403
    assert any(t.name == 'pages/403csrf.html' for t in response.templates)

    def broken_post(*args, **kwargs):
        raise RuntimeError('Проверка страницы 500')

    monkeypatch.setattr('blog.views.get_visible_post', broken_post)
    client.raise_request_exception = False
    response = client.get('/posts/1/')
    assert response.status_code == 500
    assert any(t.name == 'pages/500.html' for t in response.templates)
