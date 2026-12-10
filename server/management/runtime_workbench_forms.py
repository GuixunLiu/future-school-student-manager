"""Online filling templates for the school workbench."""

def fields(*specs):
    return [dict(key=key, label=label, type=kind, optional=bool(options))
            for key, label, kind, *options in specs]


CAMPUS_WEEK = fields(
    ('total_revenue', '总营收（万元）', 'decimal'),
    ('total_cost', '合计成本（万元）', 'decimal'),
    ('profit', '净利润（万元）', 'signed'),
    ('new_students', '新招生数', 'count'), ('renewal_students', '续费数', 'count'),
    ('renewal_rate', '续费率（%）', 'percent'), ('study_tours', '研学数', 'count'),
    ('invitations', '会销邀约数', 'count'), ('arrivals', '会销到场数', 'count'),
    ('conversion', '转化率（%）', 'percent'), ('other', '其他事项', 'text', True),
    ('support', '需纪总提供的支持', 'text', True),
)
CAMPUS_WEEK_MONTH_TARGETS = ('total_revenue', 'total_cost', 'profit')
CAMPUS_MONTH = fields(
    ('income', '总收入（元）', 'decimal'), ('cost', '总支出（元）', 'decimal'),
    ('profit', '利润（元）', 'signed'), ('students', '目前总学员数', 'count'),
    ('new_students', '新招人数', 'count'), ('renewal_students', '续费人数', 'count'),
    ('renewal_rate', '学员续费率（%）', 'percent'), ('nonrenewal', '未续费原因', 'text'),
    ('attendance', '学员出勤率（%）', 'percent'), ('absence', '未出勤原因', 'text'),
    ('study_tours', '研学实践人数', 'count'), ('conversion', '学员转化率（%）', 'percent'),
)
CAMPUS_PLAN = fields(
    ('income', '校区总收入（元）', 'decimal'), ('new_students', '新招学员总数', 'count'),
    ('renewal_students', '续费学员总数', 'count'), ('attendance', '学员平均出勤率（%）', 'percent'),
    ('renewal_rate', '学员平均续费率（%）', 'percent'), ('study_tours', '研学实践人数', 'count'),
    ('conversion', '学员转化率（体验课／研学／会销转正价课，%）', 'percent'),
    ('videos', '新媒体运营 · 每日视频条数', 'count'), ('streams', '新媒体运营 · 每周直播场数', 'count'),
    ('activities', '磨课／教研会／会销等活动次数', 'count'),
)
TEACHER_MONTH = fields(
    ('attendance', '所带班级平均出勤率（%）', 'percent'), ('renewal_rate', '学员续费率（%）', 'percent'),
    ('study_tours', '研学实践人数', 'count'), ('conversion', '学员转化率（%）', 'percent'),
    ('new_students', '新招学员', 'count'), ('renewal_students', '续费学员', 'count'),
    ('videos', '新媒体运营 · 视频条数', 'count'), ('incidents', '教学事故次数', 'count'),
    ('invitations', '研学／会销等活动邀约人数', 'count'),
    ('satisfaction', '满意度反馈 · 沟通家长人数（如启用）', 'count', True),
    ('recordings', '录课／3D 作品 · 提交次数（如启用）', 'count', True),
    ('research', '教研／课程研发 · 参与次数（如启用）', 'count', True),
    ('research_plans', '教研／课程研发 · 提交方案数（如启用）', 'count', True),
)

FORMS = {
    'campus_week': dict(title='校区周计划', owner='campus', period='week', fields=CAMPUS_WEEK),
    'feedback': dict(title='反馈截图', owner='teacher', period='week', fields=[], pictures=True),
    'feedback_statistics': dict(title='反馈截图数据统计', owner='reviewer', period='week', repeated=True,
                                fields=fields(('teacher', '老师姓名', 'text'),
                                              ('group_feedback', '班级群反馈个数', 'count'),
                                              ('absence_contact', '请假是否发信息询问家长，不回是否打语音／电话', 'yesno'),
                                              ('private_feedback', '与家长私聊沟通个数', 'count'))),
    'training': dict(title='周培训统计', owner='reviewer', period='week', repeated=True,
                     fields=fields(('trainer', '培训讲师', 'text'), ('topic', '培训主题', 'text'),
                                   ('date', '培训日期', 'date'), ('total', '累计培训', 'count'))),
    'activities': dict(title='磨课／教研会／会销等活动', owner='campus', period='week', repeated=True,
                       fields=fields(('date', '活动日期', 'date'), ('topic', '活动主题', 'text'),
                                     ('participants', '参与情况', 'text'), ('outcome', '活动成果', 'text'))),
    'campus_month': dict(title='校区运营数据月报', owner='campus', period='month', fields=CAMPUS_MONTH,
                         notes=True),
    'campus_plan': dict(title='校区月计划', owner='campus', period='month', fields=CAMPUS_PLAN),
    'teacher_month': dict(title='教师月报', owner='teacher', period='month', fields=TEACHER_MONTH),
    'teacher_plan': dict(title='教师月计划', owner='teacher', period='month', fields=TEACHER_MONTH),
    'kpi': dict(title='KPI 考核分数统计表', owner='reviewer', period='month', repeated=True,
                fields=fields(('teacher', '老师姓名', 'text'), ('score', '考核分数', 'decimal'))),
}

TEACHER_OPTIONS = ('satisfaction', 'recordings', 'research', 'research_plans')
