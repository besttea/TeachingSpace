from django.urls import path
from . import views

app_name = 'examination'

urlpatterns = [
    # Exam list and detail
    path('', views.ExamListView.as_view(), name='exam-list'),
    path('manage/', views.InstructorExamListView.as_view(), name='exam-manage'),
    path('bank/', views.instructor_bank_view, name='bank-manage'),
    path('api/bank/<int:pk>/promote/', views.bank_promote_question, name='bank-promote'),
    path('api/bank/<int:pk>/clone/', views.bank_clone_to_exam, name='bank-clone'),
    path('manage/create/', views.exam_create, name='exam-create'),
    path('manage/<int:pk>/edit/', views.exam_edit, name='exam-edit'),
    path('api/exam-describe/', views.exam_describe, name='exam-describe'),
    path('api/exam-course-kp-info/', views.exam_course_kp_info, name='exam-course-kp-info'),
    path('api/exam-course-chapters/', views.exam_course_chapters, name='exam-course-chapters'),
    path('manage/<int:pk>/review/', views.ExamReviewView.as_view(), name='exam-review'),
    path('manage/<int:pk>/questions/bulk-delete/', views.exam_questions_bulk_delete, name='exam-questions-bulk-delete'),
    path('api/<int:pk>/questions/bulk-ai-modify/', views.exam_questions_bulk_ai_modify, name='exam-questions-bulk-ai-modify'),
    path('api/<int:pk>/bulk-modify-status/', views.exam_bulk_modify_status, name='exam-bulk-modify-status'),
    path('api/answers/<int:pk>/grade/', views.exam_review_grade, name='answer-grade'),
    path('api/<int:pk>/publish/', views.exam_publish, name='exam-publish'),
    path('api/<int:pk>/ai-generate/', views.exam_ai_generate, name='exam-ai-generate'),
    path('api/<int:pk>/ai-status/', views.exam_ai_status, name='exam-ai-status'),
    path('api/<int:pk>/ai-knowledge-points/', views.exam_ai_knowledge_points,
         name='exam-ai-knowledge-points'),
    path('api/questions/<int:pk>/ai-modify/', views.question_ai_modify, name='question-ai-modify'),
    path('api/questions/<int:pk>/ai-grade/', views.question_ai_grade, name='question-ai-grade'),
    path('api/questions/<int:pk>/difficulty-adopt/', views.question_difficulty_adopt, name='question-difficulty-adopt'),
    path('api/<int:pk>/ai-grade-all/', views.exam_ai_grade_all, name='exam-ai-grade-all'),
    path('api/<int:pk>/ai-grade-status/', views.exam_ai_grade_status, name='exam-ai-grade-status'),
    path('manage/questions/<int:pk>/edit/', views.question_edit, name='question-edit'),
    path('manage/<int:exam_id>/questions/create/', views.question_create, name='question-create'),
    path('<int:pk>/', views.ExamDetailView.as_view(), name='exam-detail'),

    # Exam taking flow
    path('<int:pk>/start/', views.start_exam, name='exam-start'),
    path('<int:exam_id>/take/<int:attempt_id>/', views.TakeExamView.as_view(), name='exam-take'),

    # AJAX endpoints
    path('api/save-answer/', views.save_answer, name='save-answer'),
    path('api/submit/', views.submit_exam, name='submit-exam'),

    # Results
    path('results/<int:attempt_id>/', views.ExamResultsView.as_view(), name='exam-results'),
    path('results/<int:attempt_id>/certificate/', views.certificate_download, name='exam-certificate'),

    # Public certificate verification
    path('certificates/<str:code>/', views.certificate_verify, name='certificate-verify'),
]
