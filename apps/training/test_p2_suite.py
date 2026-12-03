"""申报书 P2 批次 tests: A2 学习路径图布局 + C1 自适应练习推荐."""

from django.test import TestCase
from django.urls import reverse

from apps.accounts.models import User
from apps.learning.models import (
    Chapter, Course, Enrollment, KnowledgePoint, Lesson,
)
from apps.training.models import Exercise, Submission
from apps.training.path_layout import layout_path


class A2LayoutTests(TestCase):
    def _kp(self, title, chapter=None):
        return KnowledgePoint.objects.create(
            course=self.course, chapter=chapter, title=title)

    def setUp(self):
        instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.course = Course.objects.create(
            title='布局课', slug='layout-course', instructor=instructor,
            difficulty_level='beginner', is_published=True)
        self.ch1 = Chapter.objects.create(
            course=self.course, title='第1章 基础', order=1)
        self.ch2 = Chapter.objects.create(
            course=self.course, title='第2章 进阶', order=2)

    def _rows(self):
        return [
            {'kp': kp, 'state': '未开始',
             'prereqs': list(kp.prerequisites.all())}
            for kp in self.course.knowledge_points.order_by('order', 'id')
        ]

    def test_chapter_tree_columns(self):
        a = self._kp('变量', self.ch1)
        b = self._kp('循环', self.ch1)
        c = self._kp('递归', self.ch2)
        graph = layout_path(self._rows())
        kp_nodes = {n['kp'].id: n for n in graph['nodes']
                    if n['kind'] == 'kp'}
        chapter_nodes = {n['label']: n for n in graph['nodes']
                         if n['kind'] == 'chapter'}
        self.assertEqual(set(chapter_nodes), {'第1章 基础', '第2章 进阶'})
        # 同章知识点同列（x 相同）；不同章不同列
        self.assertEqual(kp_nodes[a.id]['x'], kp_nodes[b.id]['x'])
        self.assertNotEqual(kp_nodes[a.id]['x'], kp_nodes[c.id]['x'])

    def test_cross_chapter_prereq_edge(self):
        a = self._kp('变量', self.ch1)
        c = self._kp('递归', self.ch2)
        c.prerequisites.add(a)
        graph = layout_path(self._rows())
        self.assertEqual(len(graph['edges']), 1)
        self.assertEqual(graph['edges'][0][0]['kp'].id, a.id)
        self.assertEqual(graph['edges'][0][1]['kp'].id, c.id)

    def test_unbound_chapter_group(self):
        self._kp('游离知识点', None)
        graph = layout_path(self._rows())
        labels = [n['label'] for n in graph['nodes']
                  if n['kind'] == 'chapter']
        self.assertIn('未分章', labels)

    def test_level_method_still_available(self):
        a = self._kp('基础', self.ch1)
        b = self._kp('进阶', self.ch1)
        b.prerequisites.add(a)
        graph = layout_path(self._rows(), method='level')
        node_map = {n['kp'].id: n for n in graph['nodes']}
        self.assertLess(node_map[a.id]['x'], node_map[b.id]['x'])
        self.assertEqual(len(graph['edges']), 1)

    def test_unknown_method_raises(self):
        with self.assertRaises(ValueError):
            layout_path(self._rows(), method='random_forest')

    def test_page_renders_svg_path(self):
        a = KnowledgePoint.objects.create(
            course=self.course, chapter=self.ch1, title='基础', order=1)
        Lesson.objects.create(chapter=self.ch1, title='基础单元',
                              order=1, status='published')
        b = KnowledgePoint.objects.create(
            course=self.course, chapter=self.ch1, title='进阶', order=2)
        b.prerequisites.add(a)
        student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        Enrollment.objects.create(student=student, course=self.course)
        self.client.force_login(student)
        response = self.client.get(reverse(
            'learning:course-detail', args=[self.course.slug]))
        self.assertContains(response, '<svg')
        self.assertContains(response, '第1章 基础')  # 章节节点
        self.assertContains(response, '基础')       # 知识点节点
        self.assertContains(response, '左 → 右为先修关系')


class C1RecommendationTests(TestCase):
    def setUp(self):
        instructor = User.objects.create_user(
            username='teacher', email='t@example.com',
            password='StrongPass123!', user_type='instructor')
        self.student = User.objects.create_user(
            username='student', email='s@example.com',
            password='StrongPass123!', user_type='student')
        self.course = Course.objects.create(
            title='推荐课', slug='rec-course', instructor=instructor,
            difficulty_level='beginner', is_published=True)
        chapter = Chapter.objects.create(
            course=self.course, title='第1章', order=1)
        self.kp_weak = KnowledgePoint.objects.create(
            course=self.course, chapter=chapter, title='弱项', order=1)
        self.kp_strong = KnowledgePoint.objects.create(
            course=self.course, chapter=chapter, title='强项', order=2)
        Enrollment.objects.create(student=self.student, course=self.course)
        self.client.force_login(self.student)

    def _exercise(self, kp, slug):
        exercise = Exercise.objects.create(
            title=slug, slug=slug, description='x', difficulty='beginner',
            course=self.course, solution_code='pass',
            test_cases=[{'input': '1', 'expected': 1}])
        exercise.knowledge_points.add(kp)
        return exercise

    def test_weak_kp_exercise_gets_badge(self):
        weak_ex = self._exercise(self.kp_weak, 'weak-ex')
        self._exercise(self.kp_strong, 'strong-ex')
        response = self.client.get(reverse('training:exercise-list'))
        self.assertContains(response, '推荐')
        self.assertIn(weak_ex.id,
                      response.context['recommended_exercise_ids'])

    def test_mastered_kp_no_badge(self):
        # 全部知识点均已掌握 → 无薄弱集 → 无推荐徽标与筛选框
        for kp in (self.kp_weak, self.kp_strong):
            exercise = self._exercise(kp, f'ex-{kp.id}')
            Submission.objects.create(
                exercise=exercise, student=self.student, code='x',
                status='passed', tests_passed=1, tests_total=1)
        response = self.client.get(reverse('training:exercise-list'))
        self.assertEqual(response.context['recommended_exercise_ids'], [])
        self.assertNotContains(response, '只看推荐')

    def test_recommended_filter(self):
        strong_ex = self._exercise(self.kp_strong, 'strong-ex')
        Submission.objects.create(
            exercise=strong_ex, student=self.student, code='x',
            status='passed', tests_passed=1, tests_total=1)
        self._exercise(self.kp_weak, 'weak-ex')
        response = self.client.get(
            reverse('training:exercise-list'), {'recommended': '1'})
        titles = [e.title for e in response.context['exercises']]
        self.assertEqual(titles, ['weak-ex'])

    def test_instructor_no_badge_context(self):
        self.client.force_login(self.course.instructor)
        response = self.client.get(reverse('training:exercise-list'))
        self.assertFalse(response.context.get('weak_kp_ids'))
