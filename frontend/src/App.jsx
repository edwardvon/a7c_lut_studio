import { useEffect, useState } from 'react'
import { Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { ToastProvider, useToast } from './context/ToastContext.jsx'
import { ConfirmProvider } from './context/ConfirmContext.jsx'
import { ChromeProvider } from './context/ChromeContext.jsx'
import { CameraProvider, useCamera } from './context/CameraContext.jsx'
import { BuildCartProvider } from './context/BuildCartContext.jsx'
import Sidebar from './components/Sidebar.jsx'
import TopBar from './components/TopBar.jsx'
import CameraConnectForm from './components/CameraConnectForm.jsx'
import { Modal } from './components/ui.jsx'
import PreviewPage from './pages/PreviewPage.jsx'
import StudioPage from './pages/StudioPage.jsx'
import LookTunePage from './pages/LookTunePage.jsx'
import LookApprovePage from './pages/LookApprovePage.jsx'
import CameraPage from './pages/CameraPage.jsx'
import PhotoReceivePage from './pages/PhotoReceivePage.jsx'
import LibraryPage from './pages/LibraryPage.jsx'
import BuildPage from './pages/BuildPage.jsx'

export default function App() {
  return (
    <ToastProvider>
      <ConfirmProvider>
        <CameraProvider>
          <BuildCartProvider>
            <Shell />
          </BuildCartProvider>
        </CameraProvider>
      </ConfirmProvider>
    </ToastProvider>
  )
}

function Shell() {
  const cam = useCamera()
  const toast = useToast()
  const location = useLocation()
  const [navOpen, setNavOpen] = useState(false)
  const [bare, setBare] = useState(false)
  const fullBleedLook = bare || location.pathname.startsWith('/studio/look/')

  // 路由切换时自动收起移动端抽屉
  useEffect(() => {
    setNavOpen(false)
  }, [location.pathname])

  return (
    <ChromeProvider value={{ setBare }}>
    <div className="flex h-full overflow-hidden">
      {navOpen ? (
        <button
          type="button"
          aria-label="关闭导航"
          className="anim-fade fixed inset-0 z-30 bg-black/65 backdrop-blur-sm lg:hidden"
          onClick={() => setNavOpen(false)}
        />
      ) : null}

      <Sidebar navOpen={navOpen} onCloseMobile={() => setNavOpen(false)} />

      <div className="flex min-w-0 flex-1 flex-col">
        {!fullBleedLook ? <TopBar onOpenNav={() => setNavOpen(true)} /> : null}
        <main className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto">
          <Routes>
            <Route path="/" element={<Navigate to="/preview" replace />} />
            <Route path="/preview" element={<PreviewPage />} />
            <Route path="/studio" element={<StudioPage onOpenNav={() => setNavOpen(true)} />} />
            <Route path="/studio/look" element={<LookTunePage />} />
            <Route path="/studio/look/:draftId" element={<LookTunePage onOpenNav={() => setNavOpen(true)} />} />
            <Route path="/studio/look/:draftId/approve" element={<LookApprovePage onOpenNav={() => setNavOpen(true)} />} />
            <Route path="/camera" element={<CameraPage />} />
            <Route path="/photos" element={<PhotoReceivePage />} />
            <Route path="/library" element={<LibraryPage />} />
            <Route path="/build" element={<BuildPage />} />
            <Route path="*" element={<Navigate to="/preview" replace />} />
          </Routes>
        </main>
      </div>

      <Modal
        open={cam.connectOpen}
        onClose={() => cam.setConnectOpen(false)}
        title="连接相机"
        subtitle="通过 7790 端口管理相机 SD 卡上的 LUT 包"
      >
        <CameraConnectForm
          autoFocus
          onConnected={() => {
            cam.setConnectOpen(false)
            toast.success('相机已连接')
          }}
        />
      </Modal>
    </div>
    </ChromeProvider>
  )
}
