import { useState, useEffect, useMemo, useCallback } from 'react'

const PAGE_SIZE = 25

export default function AuditoriaView({ authFetch }) {
  const [registros, setRegistros] = useState([])
  const [cargando, setCargando] = useState(true)
  const [error, setError] = useState('')
  const [busqueda, setBusqueda] = useState('')
  const [filtroUsuario, setFiltroUsuario] = useState('todos')
  const [filtroAccion, setFiltroAccion] = useState('todas')
  const [desde, setDesde] = useState('')
  const [hasta, setHasta] = useState('')
  const [pagina, setPagina] = useState(1)

  const cargar = useCallback(async () => {
    setCargando(true)
    setError('')
    try {
      const res = await authFetch('/auditoria')
      const data = await res.json()
      if (!res.ok) throw new Error(data.mensaje || 'No se pudo cargar la auditoría')
      setRegistros(Array.isArray(data) ? data : [])
    } catch (e) {
      setError(e.message)
    } finally {
      setCargando(false)
    }
  }, [authFetch])

  useEffect(() => { cargar() }, [cargar])

  const usuarios = useMemo(
    () => [...new Set(registros.map(r => r.usuario_username).filter(Boolean))].sort(),
    [registros]
  )

  const filtrados = useMemo(() => {
    const q = busqueda.trim().toLowerCase()
    return registros.filter(r => {
      if (filtroUsuario !== 'todos' && r.usuario_username !== filtroUsuario) return false
      if (filtroAccion !== 'todas' && r.accion !== filtroAccion) return false
      if (desde && r.fecha < desde) return false
      if (hasta && r.fecha > hasta) return false
      if (q) {
        const texto = `${r.paciente_dni} ${r.paciente_nombre} ${r.usuario_username} ${r.usuario_nombre} ${r.detalle}`.toLowerCase()
        if (!texto.includes(q)) return false
      }
      return true
    })
  }, [registros, busqueda, filtroUsuario, filtroAccion, desde, hasta])

  useEffect(() => { setPagina(1) }, [busqueda, filtroUsuario, filtroAccion, desde, hasta])

  const totalPaginas = Math.max(1, Math.ceil(filtrados.length / PAGE_SIZE))
  const visibles = filtrados.slice((pagina - 1) * PAGE_SIZE, pagina * PAGE_SIZE)
  const totalPacientes = registros.filter(r => r.accion === 'Registro de paciente').length

  const exportarCsv = () => {
    const cab = ['Fecha', 'Hora', 'Usuario', 'Nombre', 'Rol', 'Acción', 'DNI paciente', 'Paciente', 'Detalle']
    const filas = filtrados.map(r => [r.fecha, r.hora, r.usuario_username, r.usuario_nombre, r.usuario_rol, r.accion, r.paciente_dni, r.paciente_nombre, r.detalle])
    const csv = [cab, ...filas].map(f => f.map(v => `"${String(v ?? '').replace(/"/g, '""')}"`).join(',')).join('\r\n')
    const url = URL.createObjectURL(new Blob(['\ufeff' + csv], { type: 'text/csv;charset=utf-8' }))
    const a = document.createElement('a')
    a.href = url
    a.download = `auditoria_medix_${new Date().toISOString().slice(0, 10)}.csv`
    a.click()
    URL.revokeObjectURL(url)
  }

  const input = {
    padding: '7px 10px', borderRadius: '6px', border: '1px solid var(--medix-border)',
    backgroundColor: 'var(--medix-bg-input)', color: 'var(--medix-text-main)', fontSize: '13px'
  }
  const label = { fontSize: '12px', fontWeight: 600, color: 'var(--medix-text-secondary)' }

  return (
    <div style={{ display: 'flex', flexDirection: 'column', gap: '16px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: '12px' }}>
        <div>
          <h1 className="page-title">Auditoría</h1>
          <p style={{ marginTop: '4px', fontSize: '13px', color: 'var(--medix-text-secondary)' }}>
            Registro de qué usuario registró cada paciente, con fecha y hora. {totalPacientes} pacientes registrados en la bitácora.
          </p>
        </div>
        <div style={{ display: 'flex', gap: '8px' }}>
          <button type="button" className="btn-secondary" onClick={cargar}>Actualizar</button>
          <button type="button" className="btn-primary" onClick={exportarCsv} disabled={!filtrados.length}>Exportar CSV</button>
        </div>
      </div>

      <div className="medix-card" style={{ padding: '12px 16px', display: 'flex', flexWrap: 'wrap', gap: '12px', alignItems: 'flex-end' }}>
        <div style={{ flex: '1 1 220px', display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <label htmlFor="aud-busqueda" style={label}>Buscar</label>
          <input id="aud-busqueda" style={input} value={busqueda} onChange={e => setBusqueda(e.target.value)} placeholder="DNI, paciente o usuario" />
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <label htmlFor="aud-usuario" style={label}>Usuario</label>
          <select id="aud-usuario" style={input} value={filtroUsuario} onChange={e => setFiltroUsuario(e.target.value)}>
            <option value="todos">Todos</option>
            {usuarios.map(u => <option key={u} value={u}>{u}</option>)}
          </select>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <label htmlFor="aud-accion" style={label}>Acción</label>
          <select id="aud-accion" style={input} value={filtroAccion} onChange={e => setFiltroAccion(e.target.value)}>
            <option value="todas">Todas</option>
            <option value="Registro de paciente">Registro de paciente</option>
            <option value="Anexo de documento">Anexo de documento</option>
          </select>
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <label htmlFor="aud-desde" style={label}>Desde</label>
          <input id="aud-desde" type="date" style={input} value={desde} onChange={e => setDesde(e.target.value)} />
        </div>
        <div style={{ display: 'flex', flexDirection: 'column', gap: '4px' }}>
          <label htmlFor="aud-hasta" style={label}>Hasta</label>
          <input id="aud-hasta" type="date" style={input} value={hasta} onChange={e => setHasta(e.target.value)} />
        </div>
      </div>

      <div className="medix-card" style={{ overflow: 'hidden' }}>
        <div style={{ overflowX: 'auto' }}>
          <table className="medix-table">
            <thead>
              <tr>
                <th>Fecha</th>
                <th>Hora</th>
                <th>Usuario</th>
                <th>Rol</th>
                <th>Acción</th>
                <th>Paciente</th>
                <th>Detalle</th>
              </tr>
            </thead>
            <tbody>
              {cargando ? (
                <tr><td colSpan="7" style={{ textAlign: 'center', padding: '32px', color: 'var(--medix-text-secondary)' }}>Cargando auditoría...</td></tr>
              ) : error ? (
                <tr><td colSpan="7" style={{ textAlign: 'center', padding: '32px', color: 'var(--medix-alert-red)' }}>{error}</td></tr>
              ) : visibles.length === 0 ? (
                <tr><td colSpan="7" style={{ textAlign: 'center', padding: '32px', color: 'var(--medix-text-secondary)' }}>
                  No hay registros. Los nuevos pacientes registrados aparecerán aquí.
                </td></tr>
              ) : visibles.map(r => (
                <tr key={r.id}>
                  <td style={{ whiteSpace: 'nowrap' }}>{r.fecha}</td>
                  <td style={{ whiteSpace: 'nowrap' }}>{r.hora}</td>
                  <td>
                    <strong style={{ display: 'block' }}>{r.usuario_username || '—'}</strong>
                    {r.usuario_nombre && <span style={{ fontSize: '12px', color: 'var(--medix-text-secondary)' }}>{r.usuario_nombre}</span>}
                  </td>
                  <td>{r.usuario_rol || '—'}</td>
                  <td>
                    <span className={r.accion === 'Registro de paciente' ? 'medix-badge-active' : 'btn-secondary'}
                      style={r.accion === 'Registro de paciente' ? undefined : { padding: '2px 8px', fontSize: '12px', cursor: 'default' }}>
                      {r.accion}
                    </span>
                  </td>
                  <td>
                    <strong style={{ display: 'block' }}>{r.paciente_nombre || 'Sin nombre'}</strong>
                    <span style={{ fontSize: '12px', color: 'var(--medix-text-secondary)' }}>DNI: {r.paciente_dni || '—'}</span>
                  </td>
                  <td style={{ fontSize: '13px', color: 'var(--medix-text-secondary)', maxWidth: '260px' }}>{r.detalle || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        {filtrados.length > PAGE_SIZE && (
          <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', padding: '12px 16px', borderTop: '1px solid var(--medix-border)', fontSize: '13px', color: 'var(--medix-text-secondary)' }}>
            <span>{filtrados.length} registros</span>
            <div style={{ display: 'flex', gap: '6px', alignItems: 'center' }}>
              <button type="button" className="btn-secondary" disabled={pagina <= 1} onClick={() => setPagina(p => p - 1)}>Anterior</button>
              <span>{pagina} / {totalPaginas}</span>
              <button type="button" className="btn-secondary" disabled={pagina >= totalPaginas} onClick={() => setPagina(p => p + 1)}>Siguiente</button>
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
