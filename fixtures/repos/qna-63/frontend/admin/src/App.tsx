import { BrowserRouter, Navigate, Outlet, Route, Routes, useNavigate, NavLink } from 'react-router-dom';
import { BookOpen, LogOut, ShieldCheck, Users } from 'lucide-react';
import { ThemeToggle } from './components/ThemeToggle';
import LoginPage from './pages/LoginPage';
import CoursesPage from './pages/CoursesPage';
import RosterPage from './pages/RosterPage';
import UsersPage from './pages/UsersPage';
import UserDetailPage from './pages/UserDetailPage';

function RequireAdmin() {
  const token = localStorage.getItem('token');
  if (!token) return <Navigate to="/login" replace />;
  return <Outlet />;
}

function AdminLayout() {
  const navigate = useNavigate();

  function logout() {
    localStorage.removeItem('token');
    navigate('/login');
  }

  const linkClass = ({ isActive }: { isActive: boolean }) =>
    `flex items-center gap-3 whitespace-nowrap px-3 py-2 md:px-4 md:py-2.5 rounded-lg text-sm font-medium transition-colors ${
      isActive ? 'bg-accent-soft text-accent-text' : 'text-fg-muted hover:bg-surface-muted hover:text-fg'
    }`;

  return (
    <div className="flex min-h-screen flex-col md:flex-row">
      <aside className="shrink-0 border-b border-line bg-chrome md:w-60 md:border-b-0 md:border-r">
        <div className="md:sticky md:top-0 md:flex md:h-screen md:flex-col">
          <div className="flex items-center justify-between gap-3 px-4 py-3 md:border-b md:border-line md:px-5 md:py-5">
            <h1 className="flex items-center gap-2.5 text-lg font-bold text-fg">
              <span className="grid size-8 shrink-0 place-items-center rounded-lg bg-accent text-accent-fg">
                <ShieldCheck size={16} aria-hidden />
              </span>
              QnA Admin
            </h1>
            <ThemeToggle className="md:hidden" />
          </div>
          <div className="flex items-center gap-1 overflow-x-auto px-3 pb-2 md:flex-1 md:flex-col md:items-stretch md:justify-between md:p-3">
            <nav aria-label="Admin sections" className="flex gap-1 md:flex-col md:space-y-0">
              <NavLink to="/courses" className={linkClass}>
                <BookOpen size={16} aria-hidden /> Courses
              </NavLink>
              <NavLink to="/users" className={linkClass}>
                <Users size={16} aria-hidden /> Users
              </NavLink>
            </nav>
            <div className="ml-auto flex items-center gap-1 md:ml-0 md:flex-col md:items-stretch md:gap-2 md:border-t md:border-line md:pt-3">
              <ThemeToggle className="hidden md:inline-flex md:justify-center" />
              <button
                onClick={logout}
                className="flex items-center gap-3 whitespace-nowrap px-3 py-2 md:px-4 md:py-2.5 rounded-lg text-sm font-medium text-fg-muted hover:bg-surface-muted hover:text-fg transition-colors"
              >
                <LogOut size={16} aria-hidden /> Logout
              </button>
            </div>
          </div>
        </div>
      </aside>

      <main className="min-w-0 flex-1 overflow-auto">
        <Outlet />
      </main>
    </div>
  );
}

export default function App() {
  return (
    <BrowserRouter basename={import.meta.env.BASE_URL}>
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route element={<RequireAdmin />}>
          <Route element={<AdminLayout />}>
            <Route path="/courses" element={<CoursesPage />} />
            <Route path="/courses/:courseId/roster" element={<RosterPage />} />
            <Route path="/users" element={<UsersPage />} />
            <Route path="/users/:userId" element={<UserDetailPage />} />
          </Route>
        </Route>
        <Route path="*" element={<Navigate to="/courses" replace />} />
      </Routes>
    </BrowserRouter>
  );
}
