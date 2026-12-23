import React, { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { ChevronLeft, ChevronRight, X } from 'lucide-react';
import api from '../lib/api';
import ProductImage from './ProductImage';
import './discovery.css';

function Shelf({ title, items }) {
    const strip = useRef(null);
    if (!items.length) return null;
    const slide = direction => strip.current.scrollBy({ left: direction * strip.current.clientWidth * 0.75, behavior: 'smooth' });
    return <section className="shelf">
        <header><h2>{title}</h2>
            <button aria-label={'Previous ' + title} onClick={() => slide(-1)}><ChevronLeft /></button>
            <button aria-label={'Next ' + title} onClick={() => slide(1)}><ChevronRight /></button>
        </header>
        <div ref={strip} className="strip">
            {items.map(p => <Link key={p.product_id} onClick={() => {
                if (p.rec_strategy) api.post('/interactions', { type: 'click', product_id: p.product_id }).catch(() => {});
            }} to={'/product/' + p.product_id}>
                <ProductImage src={p.img_link} alt={p.product_name} height={112} />
                <strong>{p.product_name}</strong><span>{p.discounted_price || 'See details'}</span>
            </Link>)}
        </div>
    </section>;
}

export function Discovery({ section }) {
    const [picks, setPicks] = useState([]);
    const [recent, setRecent] = useState([]);
    useEffect(() => {
        const controller = new AbortController();
        const options = { signal: controller.signal, params: { section } };
        api.get('/recommendations?limit=10', options).then(({ data }) => setPicks(data)).catch(() => {});
        if (!section) api.get('/recent', options).then(({ data }) => setRecent(data)).catch(() => {});
        return () => controller.abort();
    }, [section]);
    if (section) {
        const ranked = picks.filter(p => p.rec_strategy === 'als_seed_foldin');
        return <Shelf title="Picked for you in this section" items={ranked} />;
    }
    return <>
        <Shelf title={['popularity', 'popular_by_section'].includes(picks[0]?.rec_strategy) ? 'Popular picks' : 'Picked for you'} items={picks} />
        <Shelf title="Recently viewed" items={recent} />
    </>;
}

export function Compare({ items, clear }) {
    const dialog = useRef(null);
    if (!items.length) return null;
    return <aside className="compare">
        <button className="btn btn-primary" disabled={items.length < 2} onClick={() => dialog.current.showModal()}>
            Compare ({items.length}/3)
        </button>
        <button className="btn" onClick={clear}>Clear</button>
        <dialog ref={dialog} aria-label="Compare products">
            <header><h2>Compare products</h2>
                <button aria-label="Close comparison" onClick={() => dialog.current.close()}><X /></button>
            </header>
            <div className="comparison">
                {items.map(p => <article key={p.product_id}>
                    <ProductImage src={p.img_link} alt={p.product_name} height={150} />
                    <h3>{p.discounted_price || 'Price unavailable'}</h3>
                    <strong>{p.rating || 'Unrated'} ★ · {p.rating_count || 0} reviews</strong>
                    <Link to={'/product/' + p.product_id}>{p.product_name}</Link>
                    <p>{p.about_product}</p>
                </article>)}
            </div>
        </dialog>
    </aside>;
}
