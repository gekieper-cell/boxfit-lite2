import os
import pandas as pd
from flask import Flask, render_template, request, redirect, url_for, flash, send_file
from flask_login import LoginManager, login_user, logout_user, login_required, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from models import db, User, Alumno, Pago, Configuracion
from datetime import datetime, date, timedelta
from sqlalchemy import func, extract
from io import BytesIO
from dateutil.relativedelta import relativedelta

app = Flask(__name__)

app.config['SECRET_KEY'] = os.environ.get('SECRET_KEY', 'boxfit_key')

db_url = os.environ.get('DATABASE_URL')
if db_url and db_url.startswith("postgres://"):
    db_url = db_url.replace("postgres://", "postgresql://", 1)

app.config['SQLALCHEMY_DATABASE_URI'] = db_url or 'sqlite:///gym.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

db.init_app(app)

login_manager = LoginManager(app)
login_manager.login_view = 'login'

@login_manager.user_loader
def load_user(user_id):
    return User.query.get(int(user_id))

@app.context_processor
def inject_config():
    return {'config': Configuracion, 'now': datetime.now()}

# ====================== RUTAS ======================

@app.route('/')
def index():
    if not current_user.is_authenticated:
        return redirect(url_for('login'))
    
    hoy = date.today()
    
    stats = {
        'total_alumnos': Alumno.query.filter_by(activo=True).count(),
        'alumnos_deuda': Alumno.query.filter_by(estado_cuota='deuda').count(),
        'cobranza_mes': db.session.query(func.sum(Pago.monto)).filter(
            extract('month', Pago.fecha_pago) == hoy.month,
            extract('year', Pago.fecha_pago) == hoy.year
        ).scalar() or 0,
        'proximos_vencer': Alumno.query.filter(
            Alumno.fecha_vencimiento <= hoy + timedelta(days=7),
            Alumno.fecha_vencimiento > hoy,
            Alumno.activo == True
        ).count(),
        'ultimos_pagos': Pago.query.order_by(Pago.fecha_pago.desc()).limit(5).all(),
        'deudores': Alumno.query.filter_by(estado_cuota='deuda').limit(5).all()
    }
    return render_template('dashboard.html', stats=stats)

@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        user = User.query.filter_by(username=request.form.get('username')).first()
        if user and check_password_hash(user.password, request.form.get('password')):
            login_user(user)
            flash('Bienvenido', 'success')
            return redirect(url_for('index'))
        flash('Usuario o contraseña incorrectos', 'error')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

# ====================== ALUMNOS ======================

@app.route('/alumnos')
@login_required
def alumnos():
    return render_template('alumnos.html', alumnos=Alumno.query.order_by(Alumno.fecha_inscripcion.desc()).all())

@app.route('/alumnos/nuevo', methods=['GET', 'POST'])
@login_required
def nuevo_alumno():
    if request.method == 'POST':
        try:
            nuevo = Alumno(
                nombre=request.form['nombre'],
                dni=request.form['dni'],
                telefono=request.form.get('telefono', ''),
                email=request.form.get('email', ''),
                valor_cuota=float(request.form.get('valor_cuota', Configuracion.get('cuota', 15000))),
                activo=True
            )
            nuevo.fecha_vencimiento = date.today() + relativedelta(days=30)
            db.session.add(nuevo)
            db.session.commit()
            flash('Alumno agregado', 'success')
            return redirect(url_for('alumnos'))
        except Exception as e:
            flash(f'Error: {str(e)}', 'error')
    return render_template('nuevo_alumno.html')

@app.route('/alumnos/editar/<int:id>', methods=['GET', 'POST'])
@login_required
def editar_alumno(id):
    alumno = Alumno.query.get_or_404(id)
    if request.method == 'POST':
        try:
            alumno.nombre = request.form['nombre']
            alumno.dni = request.form['dni']
            alumno.telefono = request.form.get('telefono', '')
            alumno.email = request.form.get('email', '')
            alumno.valor_cuota = float(request.form.get('valor_cuota', alumno.valor_cuota))
            alumno.activo = 'activo' in request.form
            db.session.commit()
            flash('Alumno actualizado', 'success')
            return redirect(url_for('alumnos'))
        except Exception as e:
            flash(f'Error: {str(e)}', 'error')
    return render_template('editar_alumno.html', alumno=alumno)

@app.route('/alumnos/eliminar/<int:id>')
@login_required
def eliminar_alumno(id):
    alumno = Alumno.query.get_or_404(id)
    db.session.delete(alumno)
    db.session.commit()
    flash('Alumno eliminado', 'success')
    return redirect(url_for('alumnos'))

# ====================== PAGOS ======================

@app.route('/alumnos/<int:id>/pagar', methods=['GET', 'POST'])
@login_required
def pagar(id):
    alumno = Alumno.query.get_or_404(id)
    
    if request.method == 'POST':
        try:
            metodo = request.form['metodo_pago']
            monto_original = float(request.form['monto'])
            descuento = monto_original * 0.05 if metodo == 'efectivo' else 0
            monto_final = monto_original - descuento
            
            pago = Pago(
                alumno_id=alumno.id,
                monto=monto_final,
                monto_original=monto_original,
                descuento=descuento,
                periodo_mes=date.today().month,
                periodo_anio=date.today().year,
                metodo_pago=metodo,
                comprobante=request.form.get('comprobante', '')
            )
            if metodo == 'transferencia' and request.form.get('fecha_transferencia'):
                pago.fecha_transferencia = datetime.strptime(request.form['fecha_transferencia'], '%Y-%m-%d').date()
            
            db.session.add(pago)
            
            nueva_fecha = (alumno.fecha_vencimiento + relativedelta(days=30)) if alumno.fecha_vencimiento else date.today() + relativedelta(days=30)
            alumno.fecha_vencimiento = nueva_fecha
            alumno.estado_cuota = 'al_dia'
            
            db.session.commit()
            flash(f'Pago registrado. Próximo vencimiento: {nueva_fecha.strftime("%d/%m/%Y")}', 'success')
            return redirect(url_for('alumnos'))
        except Exception as e:
            flash(f'Error: {str(e)}', 'error')
    
    return render_template('pagar.html', alumno=alumno)

@app.route('/alumnos/<int:id>/historial')
@login_required
def historial(id):
    return render_template('historial_pagos.html', 
                          alumno=Alumno.query.get_or_404(id),
                          pagos=Pago.query.filter_by(alumno_id=id).order_by(Pago.fecha_pago.desc()).all())

@app.route('/deudores')
@login_required
def deudores():
    return render_template('deudores.html', alumnos=Alumno.query.filter_by(estado_cuota='deuda').order_by(Alumno.fecha_vencimiento).all())

# ====================== REPORTES ======================

@app.route('/reportes')
@login_required
def reportes():
    hoy = date.today()
    return render_template('reportes.html',
        cobranza_dias=[{'fecha': (hoy - timedelta(days=i)).strftime('%d/%m'), 'total': db.session.query(func.sum(Pago.monto)).filter(func.date(Pago.fecha_pago) == (hoy - timedelta(days=i))).scalar() or 0} for i in range(29, -1, -1)],
        cobranza_metodo=db.session.query(Pago.metodo_pago, func.sum(Pago.monto).label('total')).group_by(Pago.metodo_pago).all(),
        alumnos_estado=db.session.query(Alumno.estado_cuota, func.count(Alumno.id)).group_by(Alumno.estado_cuota).all(),
        total_cobrado=db.session.query(func.sum(Pago.monto)).scalar() or 0
    )

@app.route('/exportar')
@login_required
def exportar():
    if current_user.role != 'admin':
        flash('Solo administradores', 'error')
        return redirect(url_for('index'))
    
    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        pd.DataFrame([{'Nombre': a.nombre, 'DNI': a.dni, 'Teléfono': a.telefono, 'Cuota': a.valor_cuota, 'Estado': a.estado_cuota, 'Vence': a.fecha_vencimiento.strftime('%d/%m/%Y') if a.fecha_vencimiento else '-'} for a in Alumno.query.all()]).to_excel(writer, sheet_name='Alumnos', index=False)
        pd.DataFrame([{'Fecha': p.fecha_pago.strftime('%d/%m/%Y'), 'Alumno': p.alumno.nombre, 'Monto': p.monto, 'Método': p.metodo_pago} for p in Pago.query.all()]).to_excel(writer, sheet_name='Pagos', index=False)
    
    output.seek(0)
    return send_file(output, download_name=f'reporte_{date.today()}.xlsx', as_attachment=True)

# ====================== CONFIGURACIÓN ======================

@app.route('/configuracion', methods=['GET', 'POST'])
@login_required
def configuracion():
    if current_user.role != 'admin':
        flash('Solo administradores', 'error')
        return redirect(url_for('index'))
    
    if request.method == 'POST':
        Configuracion.set('cuota', request.form.get('cuota', '15000'))
        Configuracion.set('nombre', request.form.get('nombre', 'BoxFit Gym'))
        Configuracion.set('logo', request.form.get('logo', '🥊'))
        flash('Configuración guardada', 'success')
        return redirect(url_for('configuracion'))
    
    return render_template('configuracion.html', config={
        'cuota': Configuracion.get('cuota', '15000'),
        'nombre': Configuracion.get('nombre', 'BoxFit Gym'),
        'logo': Configuracion.get('logo', '🥊')
    })

# ====================== INICIALIZACIÓN ======================

if __name__ == '__main__':
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username='admin').first():
            admin = User(username='admin', password=generate_password_hash('admin123'), role='admin')
            db.session.add(admin)
            db.session.commit()
    app.run(host='0.0.0.0', port=int(os.environ.get('PORT', 5000)))