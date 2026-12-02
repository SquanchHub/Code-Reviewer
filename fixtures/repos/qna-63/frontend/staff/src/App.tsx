import { BrowserRouter, Navigate, NavLink, Outlet, Route, Routes, useNavigate } from 'react-router-dom';
import { Database, FlaskConical, LogOut, MessageSquare, MessagesSquare, Tags } from 'lucide-react';
import { CourseProvider, useCourse } from './lib/CourseContext';
import LoginPage from './pages/LoginPage';
import QuestionsPage from './pages/QuestionsPage';
import AskQuestionPage from './pages/AskQuestionPage';
import QuestionDetailPage from './pages/QuestionDetailPage';
import CategoriesPage from './pages/CategoriesPage';
import ResourcesPage from './pages/ResourcesPage';
import ComparePage from './pages/ComparePage';
import { ThemeToggle } from './components/ThemeToggle';
import { Button } from './components/ui/button';
import { Select } from './components/ui/select';

function RequireAuth() {
  const token = localStorage.getItem('token');
  if (!token) return <Navigate to="/login" replace />;
  return <Outlet />;
}

function Layout() {
  const navigate = useNavigate();
  const { courses, courseId, setCourseId, refresh } = useCourse();

  function logout() {
    localStorage.removeItem('token');
    void refresh(); // clears course state so it doesn't leak into the next login
    navigate('/login');
  }

  const linkClass = ({ isActive }: { isActive: boolean }) =>
    `flex items-center gap-1.5 whitespace-nowrap rounded-lg px-3 py-1.5 text-sm font-medium transition-colors ${
      isActive ? 'bg-accent-soft text-accent-text' : 'text-fg-muted hover:bg-surface-muted hover:text-fg'
    }`;

  return (
    <div className="min-h-screen">
      <header className="sticky top-0 z-10 border-b border-line bg-chrome/95 backdrop-blur">
        <div className="max-w-5xl mx-auto px-4 sm:px-8 pt-3 pb-2 space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
            <span className="flex items-center gap-2.5 font-bold text-fg">
              <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-accent text-accent-fg">
                <MessageSquare size={16} aria-hidden />
              </span>
              Course Q&amp;A
              <span className="rounded-md bg-surface-muted px-1.5 py-0.5 text-xs font-semibold text-fg-muted">Staff</span>
            </span>
            <div className="flex min-w-0 flex-wrap items-center gap-2">
              {courses.length > 1 && (
                <label className="flex min-w-0 items-center gap-1.5 text-sm text-fg-muted">
                  Course:
                  <Select
                    value={courseId ?? ''}
                    onChange={(e) => setCourseId(Number(e.target.value))}
                    className="min-w-0 max-w-[16rem] py-1.5 text-sm"
                  >
                    {courses.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name} ({c.semester})
                      </option>
                    ))}
                  </Select>
                </label>
              )}
              <ThemeToggle />
              <Button variant="ghost" size="sm" onClick={logout} className="gap-1.5 font-medium">
                <LogOut size={16} aria-hidden /> Logout
              </Button>
            </div>
          </div>
          <nav aria-label="Staff sections" className="-mx-1 flex items-center gap-1 overflow-x-auto px-1 pb-1">
            <NavLink to="/questions" className={linkClass}>
              <MessagesSquare size={14} aria-hidden /> Questions
            </NavLink>
            <NavLink to="/categories" className={linkClass}>
              <Tags size={14} aria-hidden /> Categories
            </NavLink>
            <NavLink to="/resources" className={linkClass}>
              <Database size={14} aria-hidden /> Course materials
            </NavLink>
            <NavLink to="/compare" className={linkClass}>
              <FlaskConical size={14} aria-hidden /> Compare
            </NavLink>
          </nav>
        </div>
      </header>
      <Outlet />
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <CourseProvider>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route element={<RequireAuth />}>
            <Route element={<Layout />}>
              <Route path="/questions" element={<QuestionsPage />} />
              <Route path="/questions/new" element={<AskQuestionPage />} />
              <Route path="/questions/:questionId" element={<QuestionDetailPage />} />
              <Route path="/categories" element={<CategoriesPage />} />
              <Route path="/resources" element={<ResourcesPage />} />
              <Route path="/compare" element={<ComparePage />} />
            </Route>
          </Route>
          <Route path="*" element={<Navigate to="/questions" replace />} />
        </Routes>
      </CourseProvider>
    </BrowserRouter>
  );
}
