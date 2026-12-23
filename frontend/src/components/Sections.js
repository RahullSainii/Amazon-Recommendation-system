import React from 'react';
import { Link } from 'react-router-dom';
import { Laptop, Headphones, Smartphone, HardDrive, BatteryCharging, Gamepad2, LayoutGrid } from 'lucide-react';

export const departments = [
    { key: 'computers', label: 'Computers', icon: Laptop, emoji: '💻' },
    { key: 'audio', label: 'Audio', icon: Headphones, emoji: '🎧' },
    { key: 'mobile', label: 'Mobile', icon: Smartphone, emoji: '📱' },
    { key: 'storage', label: 'Storage', icon: HardDrive, emoji: '💾' },
    { key: 'charging', label: 'Charging', icon: BatteryCharging, emoji: '🔋' },
    { key: 'games', label: 'Games', icon: Gamepad2, emoji: '🎮' },
];

export default function Sections({ active }) {
    return <nav className="departments" aria-label="Shop by section">
        {[{key: '', label: 'All products', icon: LayoutGrid}, ...departments].map(({ key, label, icon: Icon }) =>
            <Link key={label} to={key ? '/dashboard/' + key : '/'}
                aria-current={key === active ? 'page' : undefined}>
                <Icon size={23} strokeWidth={1.8} /><span>{label}</span>
            </Link>
        )}
    </nav>;
}
