(() => {
    'use strict';

    const directoryType = document.querySelector('[name="ldap_type"]');
    const disablePolicy = document.querySelector('[name="disable_policy"]');
    if (directoryType) {
        const controls = document.querySelectorAll('[data-directory-types], [data-disable-policies]');
        const updateFields = () => controls.forEach(control => {
            const {directoryTypes, disablePolicies} = control.dataset;
            const visible = (!directoryTypes || directoryTypes.split(' ').includes(directoryType.value)) &&
                (!disablePolicies || disablePolicies.split(' ').includes(disablePolicy?.value));
            control.closest('.field').hidden = !visible;
            control.disabled = !visible;
        });
        directoryType.addEventListener('change', updateFields);
        disablePolicy?.addEventListener('change', updateFields);
        updateFields();
    }

    const finish = document.getElementById('setup-finish');
    finish?.addEventListener('submit', event => {
        const button = finish.querySelector('button[type="submit"]');
        if (button.disabled) {
            event.preventDefault();
            return;
        }
        button.disabled = true;
        const status = document.getElementById('setup-finish-status');
        status.hidden = false;
        status.textContent = '正在初始化管理数据库，请保留此页面。';
    });
})();
